"""Testy agenta regułowego bez brokera:  python -m unittest discover tests"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulator"))
sys.path.insert(0, str(ROOT / "agents"))

from config import load_config  # noqa: E402
from rule_agent import ZONES, IrrigationAgent  # noqa: E402
from world import World  # noqa: E402

BASE = ROOT / "simulator" / "config.json"
SCEN = ROOT / "simulator" / "scenarios"
TPD = 96  # kroków na dobę (15 min)
FIELDS = {"value", "agent_id", "tick", "reason", "cmd_id"}


def roundtrip(obj):
    return json.loads(json.dumps(obj))


def simulate(path=BASE, ticks=4 * TPD, agent=True, agent_kwargs=None, **over):
    """Łączy World z agentem w tej samej kolejności co Runner.run() w sim.py.

    Komendy z kroku t idą do świata na początku kroku t+1, pompa przed zaworami.
    Zwraca log prawdy i listę wysłanych komend (tick zegara, aktuator, payload).
    """
    world = World(load_config(path, over))
    ag = IrrigationAgent(log=lambda m: None, **(agent_kwargs or {})) if agent else None
    log, sent, queue = [], [], []
    if ag:
        ag.handle("agro/control", {"event": "start", "run_id": "test"})
    for _ in range(ticks):
        log += world.begin_tick()
        queue.sort(key=lambda c: (c[0] != "pump_P1", c[0], c[2]))
        for act, payload, _ in queue:
            ack, rec = world.handle_command(act, json.dumps(payload))
            log.append(rec)
            ag.handle(f"agro/actuators/{act}/ack", roundtrip(ack))
        queue = []
        out, recs = world.observe()
        log += recs
        if ag:
            clock_tick = None
            for topic, payload, _ in out:
                if topic == "clock":
                    clock_tick = payload["tick"]
                for t, p, _ in ag.handle(f"agro/{topic}", roundtrip(payload)):
                    act = t.split("/")[2]
                    queue.append((act, p, len(queue)))
                    sent.append((clock_tick, act, p))
        world.step()
    return log, sent


def states(log):
    return [r for r in log if r["type"] == "state"]


def in_band(log, zone):
    st = states(log)
    ok = sum(1 for s in st if s["zones"][zone]["theta_stress"] <= s["zones"][zone]["theta"]
             <= s["zones"][zone]["theta_fc"])
    return ok / len(st)


class TestCommandFormat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.log, cls.sent = simulate(seed=1)

    def test_exact_fields_tick_and_unique_ids(self):
        self.assertTrue(self.sent)
        for clock_tick, _, p in self.sent:
            self.assertEqual(set(p), FIELDS)
            self.assertEqual(p["tick"], clock_tick)
            self.assertTrue(p["reason"].strip())
            self.assertLessEqual(len(p["cmd_id"]), 64)
        ids = [p["cmd_id"] for _, _, p in self.sent]
        self.assertEqual(len(ids), len(set(ids)))

    def test_commands_accepted(self):
        cmds = [r for r in self.log if r["type"] == "command"]
        accepted = {r["actuator"] for r in cmds if r["accepted"]}
        self.assertIn("pump_P1", accepted)
        self.assertTrue(any(a.startswith("valve_") for a in accepted))
        rejected = [r["reason"] for r in cmds if not r["accepted"]]
        self.assertEqual(rejected, [])  # w profilu low nie ma losowych awarii zaworów


class TestEffect(unittest.TestCase):
    def test_theta_rises_when_irrigating(self):
        log, _ = simulate(seed=1)
        st = states(log)
        rises = 0
        for prev, cur in zip(st, st[1:]):
            for z, flux in cur["last_step"]["zones"].items():
                # w nocy bez deszczu jedynym źródłem wody jest nawadnianie
                if flux["irr_mm"] > 0 and flux["etc_mm"] < 0.01 and flux["rain_eff_mm"] == 0:
                    self.assertGreater(cur["zones"][z]["theta"], prev["zones"][z]["theta"], (z, cur["tick"]))
                    rises += 1
        self.assertGreater(rises, 0)

    def test_better_than_no_agent_same_weather(self):
        with_agent, _ = simulate(seed=2, ticks=6 * TPD)
        without, _ = simulate(seed=2, ticks=6 * TPD, agent=False)
        irrigated = {z for r in states(with_agent) for z, f in r["last_step"].get("zones", {}).items()
                     if f["irr_mm"] > 0}
        self.assertTrue(irrigated)
        for z in irrigated:
            min_with = min(s["zones"][z]["theta"] for s in states(with_agent))
            min_without = min(s["zones"][z]["theta"] for s in states(without))
            self.assertGreater(min_with, min_without, z)
            self.assertGreaterEqual(in_band(with_agent, z), in_band(without, z), z)


    def test_no_gaps_between_reopens(self):
        # jedna strefa, więc nie konkuruje z innymi o wolny zawór
        log, _ = simulate(seed=1, agent_kwargs={"zones": ["Z3"]})
        pattern = "".join("1" if s["zones"]["Z3"]["valve_open"] else "0" for s in states(log))
        self.assertIn("1" * 12, pattern)
        self.assertNotIn("101", pattern)
        self.assertNotIn("1001", pattern)


class TestScenarioS4(unittest.TestCase):
    """Limit 60 m³ na dobę, awaria pompy w 6. dniu, oprysk Z2 w 9. dniu."""

    @classmethod
    def setUpClass(cls):
        cls.log, _ = simulate(SCEN / "S4.json", ticks=10 * TPD, seed=1)

    def test_no_irrigation_window_respected(self):
        st = states(self.log)
        blocked = [s for s in st if s["zones"]["Z2"]["blocked"]]
        self.assertTrue(blocked)
        for s in blocked:
            self.assertFalse(s["zones"]["Z2"]["valve_open"], s["sim_time"])

    def test_no_command_storm_during_pump_fault(self):
        # kilka odrzuceń na starcie awarii jest nieuniknionych, agent dowiaduje się o niej krok później
        cmds = [r for r in self.log if r["type"] == "command"]
        rejected = [r["reason"] for r in cmds if not r["accepted"]]
        self.assertLessEqual(len([r for r in rejected if r != "device_error"]), 3, rejected)


class TestControl(unittest.TestCase):
    def test_stop(self):
        ag = IrrigationAgent(log=lambda m: None)
        self.assertFalse(ag.stopped)
        ag.handle("agro/control", {"event": "stop", "run_id": "x"})
        self.assertTrue(ag.stopped)

    def test_bad_events_are_ignored(self):
        ag = IrrigationAgent(log=lambda m: None)
        for event in ({"no_irrigation": True, "zone": "Z2", "from": "2027-07-01T05:00:00"},
                      {"no_irrigation": True, "zone": "Z2", "from": "2027-07-01T05:00:00+00:00",
                       "to": "2027-07-01T12:00:00+00:00"},
                      {"no_irrigation": True, "zone": "Z9", "from": "2027-07-01T05:00:00",
                       "to": "2027-07-01T12:00:00"}):
            ag.handle("agro/event", event)
        self.assertEqual(ag.windows, [])
        ag.handle("agro/event", {"no_irrigation": True, "zone": None, "from": "2027-07-01T05:00:00",
                                 "to": "2027-07-01T12:00:00"})
        ag.handle("agro/clock", {"tick": 20, "sim_time": "2027-07-01T05:00:00"})
        self.assertTrue(all(ag.blocked(z) for z in ZONES))

    def test_no_data_no_commands(self):
        ag = IrrigationAgent(log=lambda m: None)
        out = ag.handle("agro/clock", {"tick": 0, "sim_time": "2027-07-01T00:00:00", "scenario": "S1", "seed": 1})
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
