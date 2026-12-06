"""Podsumowanie wielu przebiegów: metryki per przebieg + średnia i odchylenie.

Przykładowe metryki (zastąpcie własnymi z fazy 1):
  comfort_pct  - % kroków z ludźmi w sali, w których 21 <= temp <= 24 C
  heater_ticks - liczba kroków z włączonym grzejnikiem (proxy energii)
  rejected     - liczba akcji odrzuconych przez symulator

Użycie:
  python eval/summarize.py runs/*
"""
import json
import statistics
import sys
from pathlib import Path


def metrics(events_path):
    with_people = comfy = heater = rejected = 0
    for line in Path(events_path).read_text(encoding="utf-8").splitlines():
        ev = json.loads(line)
        if ev["type"] == "state":
            for st in ev["state"].values():
                heater += st["heater_on"]
                if st["people"] > 0:
                    with_people += 1
                    comfy += 21.0 <= st["temp_c"] <= 24.0
        elif ev["type"] == "action" and not ev["accepted"]:
            rejected += 1
    return {
        "comfort_pct": 100.0 * comfy / with_people if with_people else float("nan"),
        "heater_ticks": heater,
        "rejected": rejected,
    }


def main(run_dirs):
    rows = []
    for d in run_dirs:
        p = Path(d) / "events.jsonl"
        if p.exists():
            m = metrics(p)
            rows.append(m)
            print(Path(d).name, {k: round(v, 2) for k, v in m.items()})
    if len(rows) < 2:
        print("Potrzeba co najmniej 2 przebiegów do policzenia rozrzutu.")
        return
    print(f"\nn = {len(rows)} przebiegów")
    for key in rows[0]:
        vals = [r[key] for r in rows]
        print(f"{key:>14}: średnia {statistics.mean(vals):.2f}, odch. std. {statistics.stdev(vals):.2f}")


if __name__ == "__main__":
    main(sys.argv[1:])
