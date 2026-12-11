"""Testy symulatora bez brokera MQTT:  python -m unittest discover tests"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulator"))

from config import load_config  # noqa: E402
from world import World  # noqa: E402

BASE = ROOT / "simulator" / "config.json"
SCEN = ROOT / "simulator" / "scenarios"


def make(path=BASE, **over):
    return World(load_config(path, over))


def run(world, ticks, commands=None):
    """Prosty przebieg; commands: {tick: [(actuator, payload)]}. Zwraca rekordy logu."""
    log = []
    for _ in range(ticks):
        log += world.begin_tick()
        for act, payload in (commands or {}).get(world.tick, []):
            log.append(world.handle_command(act, payload)[1])
        log += world.observe()[1]
        world.step()
    return log


def cmd(world, value, cmd_id, **extra):
    return {"value": value, "agent_id": "test", "tick": world.tick, "reason": "test", "cmd_id": cmd_id, **extra}


class TestDeterminism(unittest.TestCase):
    def test_same_seed_same_log(self):
        a = run(make(seed=5), 300)
        b = run(make(seed=5), 300)
        self.assertEqual(json.dumps(a), json.dumps(b))

    def test_different_seed_differs(self):
        a = run(make(seed=5), 100)
        b = run(make(seed=6), 100)
        self.assertNotEqual(json.dumps(a), json.dumps(b))

    def test_weather_and_noise_independent_of_actions(self):
        w1, w2 = make(seed=3), make(seed=3)
        on = {10: [("pump_P1", {"value": True, "agent_id": "t", "tick": 10, "reason": "r", "cmd_id": "a"}),
                   ("valve_Z1", {"value": {"action": "open", "duration_min": 120}, "agent_id": "t",
                                 "tick": 10, "reason": "r", "cmd_id": "b"})]}
        s1 = [r for r in run(w1, 200) if r["type"] == "state"]
        s2 = [r for r in run(w2, 200, on) if r["type"] == "state"]
        self.assertEqual([r["weather"] for r in s1], [r["weather"] for r in s2])
        self.assertEqual([r["sensors"]["weather_air_temp"] for r in s1],
                         [r["sensors"]["weather_air_temp"] for r in s2])
        self.assertGreater(s2[-1]["zones"]["Z1"]["theta"], s1[-1]["zones"]["Z1"]["theta"])


class TestValidation(unittest.TestCase):
    def setUp(self):
        self.w = make()
        run(self.w, 2)

    def ack(self, act, payload):
        return self.w.handle_command(act, payload)[0]

    def test_rejections(self):
        w = self.w
        cases = [
            ("valve_Z1", b"{zly json", "invalid_json"),
            ("valve_Z1", "[1]", "payload_not_object"),
            ("valve_Z1", {"value": {"action": "close"}}, "missing_field:agent_id"),
            ("valve_Z9", cmd(w, {"action": "close"}, "c1"), "unknown_zone"),
            ("sprinkler_1", cmd(w, True, "c2"), "unknown_actuator"),
            ("valve_Z1", cmd(w, {"action": "open", "duration_min": 121}, "c3"), "duration_out_of_range"),
            ("valve_Z1", cmd(w, {"action": "open", "duration_min": 0}, "c4"), "duration_out_of_range"),
            ("valve_Z1", cmd(w, {"action": "open", "duration_min": 10.5}, "c5"), "duration_not_integer"),
            ("valve_Z1", cmd(w, {"action": "open", "duration_min": True}, "c6"), "duration_not_integer"),
            ("valve_Z1", cmd(w, {"action": "open"}, "c7"), "missing_field:duration_min"),
            ("valve_Z1", cmd(w, {"action": "open", "duration_min": 10}, "c8"), "pump_off"),
            ("valve_Z1", cmd(w, "open", "c9"), "value_must_be_object"),
            ("pump_P1", cmd(w, 1, "c10"), "value_must_be_bool"),
            ("pump_P1", cmd(w, True, "c11", extra="x"), "unexpected_field:extra"),
            ("pump_P1", {**cmd(w, True, "c12"), "tick": w.tick + 1}, "tick_in_future"),
            ("pump_P1", {**cmd(w, True, "c13"), "tick": "2"}, "invalid_field:tick"),
            ("pump_P1", {**cmd(w, True, "c14"), "reason": "x" * 301}, "reason_too_long"),
            ("pump_P1", {**cmd(w, True, "c15"), "reason": " "}, "invalid_field:reason"),
        ]
        for act, payload, reason in cases:
            with self.subTest(reason=reason):
                a = self.ack(act, payload)
                self.assertFalse(a["accepted"])
                self.assertEqual(a["reason"], reason)

    def test_accept_and_duplicate(self):
        a = self.ack("pump_P1", cmd(self.w, True, "ok1"))
        self.assertEqual((a["accepted"], a["reason"], a["cmd_id"]), (True, None, "ok1"))
        self.assertEqual(self.ack("pump_P1", cmd(self.w, True, "ok1"))["reason"], "duplicate_cmd_id")
        self.assertTrue(self.ack("valve_Z2", cmd(self.w, {"action": "open", "duration_min": 30}, "ok2"))["accepted"])

    def test_stale_command(self):
        run(self.w, 10)
        p = {**cmd(self.w, True, "old"), "tick": 0}
        self.assertEqual(self.ack("pump_P1", p)["reason"], "stale_command")


class TestPhysicsAndFaults(unittest.TestCase):
    def test_valve_closes_itself_and_irrigates(self):
        w = make()
        run(w, 1)
        w.handle_command("pump_P1", cmd(w, True, "p"))
        w.handle_command("valve_Z3", cmd(w, {"action": "open", "duration_min": 40}, "v"))
        before = w.used_total
        run(w, 4)
        self.assertFalse(w.zones["Z3"]["valve_open"])
        self.assertAlmostEqual(w.used_total - before, 6.0 * 40 / 60, places=6)

    def test_pump_outage_from_config(self):
        w = make(SCEN / "S4.json")
        start = (6 - 1) * 96 + 8 * 4
        log = run(w, start + 1)
        self.assertEqual(w.pump["fault"], "offline")
        self.assertEqual(w.handle_command("pump_P1", cmd(w, True, "p"))[0]["reason"], "device_fault")
        log += run(w, 24)
        ends = [r for r in log if r["type"] == "fault" and r["action"] == "end"]
        self.assertEqual(len(ends), 1)
        self.assertIsNone(w.pump["fault"])

    def test_daily_limit(self):
        w = make(field={"daily_limit_m3": 1.0})
        run(w, 1)
        w.handle_command("pump_P1", cmd(w, True, "p"))
        w.handle_command("valve_Z1", cmd(w, {"action": "open", "duration_min": 120}, "v"))
        run(w, 8)
        self.assertAlmostEqual(w.used_today, 1.0, places=6)
        w.handle_command("pump_P1", cmd(w, False, "p2"))
        self.assertEqual(w.handle_command("pump_P1", cmd(w, True, "p3"))[0]["reason"], "daily_limit_reached")

    def test_tank_low(self):
        w = make()
        w.tank["m3"] = 0.01 * w.tank["capacity_m3"]
        self.assertEqual(w.handle_command("pump_P1", cmd(w, True, "p"))[0]["reason"], "tank_low")

    def test_sensor_stuck_and_live_injection(self):
        w = make(SCEN / "S5.json")
        states = [r for r in run(w, 3 * 96 + 20) if r["type"] == "state"]
        stuck = [s["sensors"]["soil_vwc_Z3"]["measured"] for s in states[3 * 96 + 1:]]
        self.assertEqual(len(set(stuck)), 1)
        ok, reason, _ = w.inject({"type": "valve_offline", "target": "valve_Z1", "duration_ticks": 2})
        self.assertTrue(ok, reason)
        self.assertEqual(w.zones["Z1"]["valve_fault"], "offline")
        self.assertFalse(w.inject({"type": "meteor", "target": "pump_P1"})[0])
        self.assertTrue(w.inject({"type": "clear", "target": "all"})[0])
        self.assertEqual(w.faults, [])

    def test_set_disturbance_live(self):
        w = make()
        ok, _, _ = w.inject({"type": "set_disturbance", "name": "dropout", "params": {"prob": 1.0}})
        self.assertTrue(ok)
        due, truth = w.sensor_readings()
        self.assertFalse(any(sid.startswith("soil_vwc") for sid, _ in due))
        self.assertFalse(w.inject({"type": "set_disturbance", "name": "dropout", "params": {"foo": 1}})[0])

    def test_all_scenarios_load_and_run(self):
        for p in sorted(SCEN.glob("S*.json")):
            with self.subTest(p.name):
                run(make(p), 50)


if __name__ == "__main__":
    unittest.main()
