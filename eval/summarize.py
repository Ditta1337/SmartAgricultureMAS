"""Podsumowanie przebiegów z logu prawdy (runs/<id>/events.jsonl): metryki + średnia ± odch. std.

Metryki z fazy 1 (format logu: docs/simulator.md):
  M1 - zużycie wody: water.used_total_m3 z ostatniego rekordu state / 2 ha  [m³/ha]
  M2 - % kroków (strefa × krok), w których theta_stress <= theta <= theta_fc
  M3 - liczba godzin (strefa × godzina) z theta < theta_stress
  odrzucone - liczba rekordów command z accepted: false (oraz wszystkie komendy dla kontekstu)

Użycie:
  python eval/summarize.py runs/*
"""
import argparse
import json
import statistics
from pathlib import Path

AREA_HA = 2.0


def metrics(events_path):
    minutes_per_tick = 15
    cfg = Path(events_path).with_name("config.json")
    if cfg.exists():
        minutes_per_tick = json.loads(cfg.read_text(encoding="utf-8")).get("minutes_per_tick", 15)

    seed = None
    used_m3 = 0.0
    zone_steps = in_range = stress_steps = 0
    commands = rejected = 0
    for line in Path(events_path).read_text(encoding="utf-8").splitlines():
        ev = json.loads(line)
        if ev["type"] == "run_start":
            seed = ev.get("seed")
        elif ev["type"] == "state":
            used_m3 = ev["water"]["used_total_m3"]
            for z in ev["zones"].values():
                zone_steps += 1
                in_range += z["theta_stress"] <= z["theta"] <= z["theta_fc"]
                stress_steps += z["theta"] < z["theta_stress"]
        elif ev["type"] == "command":
            commands += 1
            rejected += not ev["accepted"]

    return {
        "seed": seed,
        "M1_m3_ha": used_m3 / AREA_HA,
        "M2_pct": 100.0 * in_range / zone_steps if zone_steps else float("nan"),
        "M3_h": stress_steps * minutes_per_tick / 60.0,
        "komendy": commands,
        "odrzucone": rejected,
    }


KEYS = ["M1_m3_ha", "M2_pct", "M3_h", "komendy", "odrzucone"]


def table(rows, names):
    out = ["| przebieg | seed | " + " | ".join(KEYS) + " |",
           "| --- | --- |" + " --- |" * len(KEYS)]
    for name, r in zip(names, rows):
        out.append(f"| {name} | {r['seed']} | " + " | ".join(f"{r[k]:.2f}" if isinstance(r[k], float)
                                                           else str(r[k]) for k in KEYS) + " |")
    if len(rows) >= 2:
        out.append("| **średnia ± odch. std.** | | " + " | ".join(
            f"{statistics.mean(r[k] for r in rows):.2f} ± {statistics.stdev(r[k] for r in rows):.2f}"
            for k in KEYS) + " |")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Metryki M1–M3 i odrzucone komendy z logów przebiegów")
    ap.add_argument("run_dirs", nargs="+")
    args = ap.parse_args()

    rows, names = [], []
    for d in args.run_dirs:
        p = Path(d) / "events.jsonl"
        if p.exists() and p.stat().st_size:
            rows.append(metrics(p))
            names.append(Path(d).name)
    if not rows:
        print("Brak plików events.jsonl.")
        return
    print(table(rows, names))
    if len(rows) < 2:
        print("\nPotrzeba co najmniej 2 przebiegów do policzenia rozrzutu.")


if __name__ == "__main__":
    main()
