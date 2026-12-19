"""Testy wariantu A bez brokera:  python -m unittest discover tests"""
import sys
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mas_harness import BASE, SCEN, TPD, in_band, simulate, states, stress_hours  # noqa: E402

from common import PERFORMATIVES, load_config  # noqa: E402
from logger_agent import LoggerAgent  # noqa: E402
from safety_agent import validate_plan  # noqa: E402
from valve_agent import ValveAgent  # noqa: E402

ENVELOPE = {"performative", "from", "to", "conversation_id", "type", "content", "tick", "sim_time"}


def agent_messages(bus):
    return [p for t, p in bus.messages if t.startswith("agro/agents/") or t in ("agro/plan", "agro/plan/verdict")]


def notes(bus, text):
    return [p for t, p in bus.messages if t == "agro/notify" and text in p["text"]]


class TestProtocolS1(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.log, cls.bus = simulate(seed=1)

    def test_envelope(self):
        msgs = agent_messages(self.bus)
        self.assertTrue(msgs)
        for m in msgs:
            self.assertEqual(set(m), ENVELOPE)
            self.assertIn(m["performative"], PERFORMATIVES)

    def test_full_conversation(self):
        # jedna rozmowa: request -> propose (resource) -> propose (plan) -> accept -> accept -> request -> agree -> inform
        convs = {}
        for m in agent_messages(self.bus):
            convs.setdefault(m["conversation_id"], []).append((m["from"], m["to"], m["type"], m["performative"]))
        full = [c for c in convs.values() if ("planner", "resource", "water_budget", "accept") in c]
        self.assertTrue(full)
        c = full[0]
        for step in [("planner", "resource", "water_budget", "request"),
                     ("resource", "planner", "water_budget", "propose"),
                     ("planner", "safety", "plan", "propose"),
                     ("safety", "planner", "verdict", "accept")]:
            self.assertIn(step, c)
        self.assertTrue(any(s[1].startswith("valve_") and s[3] == "request" for s in c))
        self.assertTrue(any(s[0].startswith("valve_") and s[3] == "agree" for s in c))
        self.assertTrue(any(s[0].startswith("valve_") and s[3] == "inform" for s in c))

    def test_only_valve_and_resource_command_actuators(self):
        cmds = [r for r in self.log if r["type"] == "command"]
        self.assertTrue(cmds)
        for r in cmds:
            expected = "resource" if r["actuator"] == "pump_P1" else r["actuator"]
            self.assertEqual(r["agent_id"], expected)
            self.assertTrue(r["payload"]["reason"].strip())
        self.assertEqual([r["reason"] for r in cmds if not r["accepted"]], [])

    def test_decision_cadence(self):
        decisions = [p["tick"] for t, p in self.bus.messages if t == "agro/log/decision"]
        self.assertTrue(decisions)
        self.assertTrue(all(t % 4 == 0 for t in decisions))

    def test_keeps_zones_in_band(self):
        for z in ("Z1", "Z2", "Z3", "Z4"):
            self.assertEqual(stress_hours(self.log, z), 0, z)
            self.assertGreater(in_band(self.log, z), 0.95, z)


class TestDecisionCadenceConfig(unittest.TestCase):
    def test_cadence_from_config(self):
        _, bus = simulate(seed=1, ticks=TPD, agent_cfg={"planner": {"decision_every_ticks": 1}})
        decisions = [p["tick"] for t, p in bus.messages if t == "agro/log/decision"]
        self.assertEqual(decisions, list(range(TPD)))

    def test_cadence_eight_ticks(self):
        _, bus = simulate(seed=1, ticks=TPD, agent_cfg={"planner": {"decision_every_ticks": 8}})
        decisions = [p["tick"] for t, p in bus.messages if t == "agro/log/decision"]
        self.assertTrue(decisions)
        self.assertTrue(all(t % 8 == 0 for t in decisions))
        self.assertEqual(decisions, list(range(0, TPD, 8)))

    def test_invalid_cadence_rejected(self):
        from planner_agent import PlannerAgent
        cfg = load_config(overrides={"planner": {"decision_every_ticks": 0}})
        with self.assertRaises(ValueError):
            PlannerAgent(cfg, log=lambda m: None)


class TestScenarios(unittest.TestCase):
    def test_s4_window_limit_and_pump_fault(self):
        log, bus = simulate(SCEN / "S4.json", ticks=10 * TPD, seed=1)
        st = states(log)
        blocked = [s for s in st if s["zones"]["Z2"]["blocked"]]
        self.assertTrue(blocked)
        self.assertFalse(any(s["zones"]["Z2"]["valve_open"] for s in blocked))
        days = [r["used_yesterday_m3"] for r in log if r["type"] == "day_reset"]
        self.assertTrue(all(d <= 60.0 + 1e-6 for d in days), days)
        self.assertTrue(notes(bus, "awaria"))
        rejected = Counter(r["reason"] for r in log if r["type"] == "command" and not r["accepted"])
        self.assertLessEqual(sum(v for k, v in rejected.items() if k != "device_error"), 8, rejected)

    def test_s4_drift_detected_and_zone_irrigated(self):
        log, bus = simulate(SCEN / "S4.json", ticks=6 * TPD, seed=1)
        self.assertTrue(notes(bus, "soil_vwc_Z2 dryfuje"))
        z2 = [p for t, p in bus.messages if t == "agro/zone/Z2/state"]
        self.assertEqual(z2[-1]["fault"], "drift")
        self.assertTrue(any(f["irr_mm"] > 0 for s in states(log) for z, f in s["last_step"].get("zones", {}).items()
                            if z == "Z2"))

    def test_s5_stuck_sensor_detected(self):
        log, bus = simulate(SCEN / "S5.json", ticks=6 * TPD, seed=3)
        self.assertTrue(notes(bus, "soil_vwc_Z3 zawieszony"))
        z3 = [p for t, p in bus.messages if t == "agro/zone/Z3/state"]
        self.assertEqual(z3[-1]["source"], "model")
        self.assertEqual(stress_hours(log, "Z3"), 0)

    def test_stuck_after_drift_wins(self):
        faults = [{"type": "sensor_stuck", "target": "soil_vwc_Z2", "day": 4}]
        _, bus = simulate(SCEN / "S4.json", ticks=5 * TPD, seed=1, faults=faults)
        self.assertTrue(notes(bus, "soil_vwc_Z2 dryfuje"))
        z2 = [p for t, p in bus.messages if t == "agro/zone/Z2/state"][-1]
        self.assertEqual((z2["fault"], z2["source"]), ("stuck", "model"))

    def test_no_false_drift_in_s1(self):
        _, bus = simulate(seed=2, ticks=10 * TPD)
        self.assertEqual(notes(bus, "dryfuje"), [])


class TestAgentFailures(unittest.TestCase):
    def test_killed_sensor_agent(self):
        log, bus = simulate(seed=1, ticks=2 * TPD, kill={60: ["sensor_Z3"]})
        decisions = [p["rationale"] for t, p in bus.messages if t == "agro/log/decision" and p["tick"] > 80]
        self.assertTrue(all("Z3: brak aktualnego stanu" in r for r in decisions))
        valve_z3 = [r for r in log if r["type"] == "command" and r["actuator"] == "valve_Z3" and r["tick"] > 80]
        self.assertEqual(valve_z3, [])
        self.assertTrue(notes(bus, "brak stanu strefy Z3"))

    def test_killed_safety_means_no_actuation(self):
        log, bus = simulate(seed=1, ticks=TPD, kill={0: ["safety"]})
        self.assertEqual([r for r in log if r["type"] == "command"], [])
        self.assertTrue(notes(bus, "safety nie odpowiada"))

    def test_killed_valve_agent(self):
        _, bus = simulate(seed=1, ticks=2 * TPD, kill={0: ["valve_Z3"]})
        self.assertTrue(notes(bus, "valve_Z3 nie odpowiada"))


class TestSafetyRules(unittest.TestCase):
    def ctx(self, **over):
        c = {"tick": 100, "sim_time": "2027-07-02T01:00:00", "plan_tick": 100, "zones": ["Z1", "Z2", "Z3", "Z4"],
             "minutes": 15, "max_open": 2, "max_plan_age": 4, "horizon_h": 24, "schedule": {},
             "valve_fault": {}, "pump_fault": None, "tank_pct": 80.0, "min_tank_pct": 5.0,
             "water_left_m3": None, "flow_m3_h": 6.0, "windows": []}
        c.update(over)
        return c

    def plan(self, items, **over):
        p = {"plan_id": "p1", "variant": "A", "created": "2027-07-02T01:00:00", "items": items, "rationale": "x"}
        p.update(over)
        return p

    def item(self, zone, dur=60, start="2027-07-02T01:00:00"):
        return {"zone": zone, "start": start, "duration_min": dur}

    def test_good_plan(self):
        self.assertEqual(validate_plan(self.plan([self.item("Z1"), self.item("Z3")]), self.ctx()), [])

    def test_rejections_name_the_problem(self):
        cases = [
            (self.plan([self.item("Z1", 140)]), self.ctx(), "duration_out_of_range:Z1=140"),
            (self.plan([self.item("Z9")]), self.ctx(), "unknown_zone:Z9"),
            (self.plan([{"zone": "Z1", "start": "2027-07-02T01:00:00"}]), self.ctx(),
             "missing_field:items[0].duration_min"),
            (self.plan([self.item("Z1"), self.item("Z2"), self.item("Z3")]), self.ctx(), "too_many_open_valves:3>2"),
            (self.plan([self.item("Z1")]), self.ctx(tick=106), "stale_plan:6"),
            (self.plan([self.item("Z1")]), self.ctx(pump_fault="offline"), "pump_fault"),
            (self.plan([self.item("Z1")]), self.ctx(valve_fault={"Z1": "offline"}), "valve_fault:Z1"),
            (self.plan([self.item("Z1")]), self.ctx(water_left_m3=2.0), "water_limit:6.0>2.0"),
            (self.plan([self.item("Z2")]), self.ctx(windows=[("Z2", datetime(2027, 7, 2, 1, 30),
                                                              datetime(2027, 7, 2, 5))]),
             "no_irrigation_window:Z2"),
            (self.plan([self.item("Z1"), self.item("Z1")]), self.ctx(), "duplicate_zone:Z1"),
            (self.plan([self.item("Z1", start="2027-07-01T20:00:00")]), self.ctx(), "start_in_past:Z1"),
            (self.plan([self.item("Z1")], variant="B", rationale=""), self.ctx(), "missing_field:rationale"),
            (self.plan([self.item("Z1")], extra=1), self.ctx(), "unexpected_field:extra"),
        ]
        for plan, ctx, expected in cases:
            self.assertIn(expected, validate_plan(plan, ctx), expected)

    def test_non_finite_and_float_durations(self):
        self.assertIn("duration_not_integer:Z1=inf", validate_plan(self.plan([self.item("Z1", float("inf"))]), self.ctx()))
        self.assertIn("duration_not_integer:Z1=nan", validate_plan(self.plan([self.item("Z1", float("nan"))]), self.ctx()))
        self.assertEqual(validate_plan(self.plan([self.item("Z1", 60.0)]), self.ctx()), [])

    def test_water_counts_overlapping_pump_time_once(self):
        # Z1 przyjęta na kroki 99–104 (90 min), Z2 na 101–106: pompa pracuje w krokach 99–106,
        # czyli 120 min = 12 m³ (wcześniej liczone 90 + 90 min = 18 m³)
        ctx = self.ctx(schedule={"Z1": (99, 105, 90)}, water_tick=99, water_left_m3=12.0)
        self.assertEqual(validate_plan(self.plan([self.item("Z2", 90)]), ctx), [])
        ctx = self.ctx(schedule={"Z1": (99, 105, 90)}, water_tick=99, water_left_m3=11.0)
        self.assertIn("water_limit:12.0>11.0", validate_plan(self.plan([self.item("Z2", 90)]), ctx))

    def test_concurrency_counts_running_doses(self):
        ctx = self.ctx(schedule={"Z1": (99, 104), "Z2": (99, 104)})
        self.assertIn("too_many_open_valves:3>2", validate_plan(self.plan([self.item("Z3")]), ctx))
        # ta sama strefa zastępuje swoją dawkę, więc nadal są 2 zawory
        self.assertEqual(validate_plan(self.plan([self.item("Z1")]), ctx), [])


class TestValveRejections(unittest.TestCase):
    def setUp(self):
        self.v = ValveAgent("Z1", load_config(), log=lambda m: None)
        self.v.handle("agro/clock", {"tick": 10, "sim_time": "2027-07-01T02:30:00"})
        out = self.v.handle("agro/agents/valve_Z1/msg", {
            "performative": "request", "from": "planner", "to": "valve_Z1", "conversation_id": "c1",
            "type": "irrigate", "tick": 10, "sim_time": "2027-07-01T02:30:00",
            "content": {"plan_id": "p1", "zone": "Z1", "start": "2027-07-01T02:30:00", "duration_min": 60,
                        "reason": "test"}})
        self.cmd = [p for t, p, _ in out if t.endswith("/set")][0]

    def ack(self, cmd, accepted, reason):
        return self.v.handle("agro/actuators/valve_Z1/ack", {"cmd_id": cmd["cmd_id"], "tick": 11,
                                                             "sim_time": "x", "accepted": accepted, "reason": reason})

    def test_retries_are_limited(self):
        cmd, sent = self.cmd, 1
        for tick in range(11, 20):
            out = self.ack(cmd, False, "device_error") if cmd else []
            fails = [p for t, p, _ in out if t.endswith("/msg") and p["performative"] == "failure"]
            if fails:
                self.assertEqual(fails[0]["content"]["reason"], "device_error")
                break
            out = self.v.handle("agro/clock", {"tick": tick, "sim_time": "2027-07-01T02:45:00"})
            cmds = [p for t, p, _ in out if t.endswith("/set")]
            cmd = cmds[0] if cmds else None
            sent += len(cmds)
        self.assertEqual(sent, 1 + self.v.cfg["valve"]["max_retries"])

    def test_stale_command_with_hint_is_retried(self):
        out = self.ack(self.cmd, False, "stale_command:tick=7 (now 12, max age 4)")
        self.assertFalse([p for t, p, _ in out if p.get("performative") == "failure"])
        out = self.v.handle("agro/clock", {"tick": 12, "sim_time": "2027-07-01T03:00:00"})
        self.assertTrue([p for t, p, _ in out if t.endswith("/set")])

    def test_retry_shortened_to_approved_slot(self):
        self.ack(self.cmd, False, "pump_off")
        out = self.v.handle("agro/clock", {"tick": 12, "sim_time": "2027-07-01T03:00:00"})
        cmd = [p for t, p, _ in out if t.endswith("/set")][0]
        self.assertEqual(cmd["value"]["duration_min"], 30)

    def test_float_duration_accepted(self):
        out = self.v.handle("agro/agents/valve_Z1/msg", {
            "performative": "request", "from": "planner", "to": "valve_Z1", "conversation_id": "c2",
            "type": "irrigate", "tick": 10, "sim_time": "2027-07-01T02:30:00",
            "content": {"plan_id": "p2", "zone": "Z1", "start": "2027-07-01T02:30:00", "duration_min": 45.0}})
        self.assertEqual([p for t, p, _ in out if t.endswith("/set")][0]["value"]["duration_min"], 45)

    def test_format_error_not_repeated(self):
        out = self.ack(self.cmd, False, "invalid_field:reason")
        self.assertTrue(any(p["performative"] == "failure" for t, p, _ in out if t.endswith("/msg")))
        out = self.v.handle("agro/clock", {"tick": 11, "sim_time": "2027-07-01T02:45:00"})
        self.assertFalse([p for t, p, _ in out if t.endswith("/set")])


class TestLogger(unittest.TestCase):
    def test_late_start_and_bad_run_id(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            lg = LoggerAgent(load_config(), d, log=lambda m: None)
            lg.handle("agro/notify", {"text": "x"})
            lg.handle("agro/control", {"event": "stop", "run_id": "late_run"})
            lines = (Path(d) / "late_run" / "agents.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue((Path(d) / "late_run" / "agents_summary.json").exists())
            lg = LoggerAgent(load_config(), d, log=lambda m: None)
            lg.handle("agro/control", {"event": "start", "run_id": "../../escape"})
            self.assertFalse((Path(d).parent / "escape").exists())


if __name__ == "__main__":
    unittest.main()
