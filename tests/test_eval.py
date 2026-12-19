"""Testy ewaluacji bez brokera:  python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))

from run_eval import VARIANTS, check_run  # noqa: E402
from summarize import metrics, report  # noqa: E402


def state(theta, used):
    return {"type": "state", "water": {"used_total_m3": used},
            "zones": {"Z1": {"theta": theta, "theta_stress": 20.0, "theta_fc": 32.0}}}


def command(reason):
    return {"type": "command", "accepted": reason is None, "reason": reason}


START = {"type": "run_start", "seed": 1, "ticks": 4}
END = {"type": "run_end", "interrupted": False, "ticks_done": 4, "sync_timeouts": 0}


class TestEval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_dir(self, name, *events):
        d = self.tmp / name
        d.mkdir()
        (d / "events.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        return d

    def test_metrics(self):
        # 20 i 32 to granice zakresu (wliczone), 19 to stres, 33 to przelanie
        d = self.run_dir("x_seed1", START, state(20.0, 1), state(32.0, 2), state(19.0, 3), state(33.0, 10),
                         command(None), command("pump_off"),
                         command("out_of_range:value.duration_min=360 (1..120)"), END)
        m = metrics(d / "events.jsonl")
        self.assertEqual((m["M1_m3_ha"], m["M2_pct"], m["M3_h"]), (5.0, 50.0, 0.25))
        self.assertEqual((m["komendy"], m["odrzucone"]), (3, 2))
        self.assertEqual(m["powody"], {"pump_off": 1, "out_of_range": 1})

    def test_scenarios_are_not_mixed(self):
        dirs = [self.run_dir(n, START, state(25.0, used), END)
                for n, used in (("a_S1_seed1", 2), ("a_S1_seed2", 6), ("a_S4_seed1", 100))]
        out = report(dirs)
        self.assertIn("| a_S1 | 2 | 2.00 ± 1.41 |", out)
        self.assertIn("| a_S4 | 1 | 50.00 |", out)

    def test_variants_include_mas_and_baselines(self):
        self.assertEqual(VARIANTS["mas"], [["agents/run_mas.py", "--quiet"]])
        self.assertEqual(VARIANTS["regulowy"], [["agents/rule_agent.py"]])
        self.assertEqual(VARIANTS["brak"], [])

    def test_check_run(self):
        ok = self.run_dir("ok", START, command(None), END)
        self.assertIsNone(check_run(ok, True))
        for name, events in {
            "brak_konca": (START, command(None)),
            "krotki": (START, command(None), {**END, "ticks_done": 3}),
            "timeout": (START, command(None), {**END, "sync_timeouts": 2}),
            "bez_komend": (START, END),
        }.items():
            with self.subTest(name):
                self.assertIsNotNone(check_run(self.run_dir(name, *events), True))


if __name__ == "__main__":
    unittest.main()
