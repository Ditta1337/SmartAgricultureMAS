"""Podsumowanie przebiegów z logu prawdy (runs/<id>/events.jsonl): metryki + średnia ± odch. std.

Metryki z fazy 1 (format logu: docs/simulator.md):
  M1 - zużycie wody: water.used_total_m3 z ostatniego rekordu state / 2 ha  [m³/ha]
  M2 - % kroków (strefa × krok), w których theta_stress <= theta <= theta_fc
  M3 - liczba godzin (strefa × godzina) z theta < theta_stress
  odrzucone - liczba rekordów command z accepted: false (oraz wszystkie komendy dla kontekstu)
  powody    - kody odrzuceń (część reason przed pierwszym ":") z liczbą wystąpień

Przebiegi są grupowane po nazwie katalogu do "_seed<N>" (np. eval_brak_S4_14d_seed1 -> eval_brak_S4_14d).

Użycie:
  python eval/summarize.py runs/*
"""
import argparse
import json
import re
import statistics
from collections import Counter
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
    reasons = Counter()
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
            if not ev["accepted"]:
                rejected += 1
                reasons[ev["reason"].split(":")[0]] += 1

    return {
        "seed": seed,
        "M1_m3_ha": used_m3 / AREA_HA,
        "M2_pct": 100.0 * in_range / zone_steps if zone_steps else float("nan"),
        "M3_h": stress_steps * minutes_per_tick / 60.0,
        "komendy": commands,
        "odrzucone": rejected,
        "powody": reasons,
    }


KEYS = ["M1_m3_ha", "M2_pct", "M3_h", "komendy", "odrzucone"]


def table(rows, names):
    out = ["| przebieg | seed | " + " | ".join(KEYS) + " |",
           "| --- | --- |" + " --- |" * len(KEYS)]
    for name, r in zip(names, rows):
        out.append(f"| {name} | {r['seed']} | " + " | ".join(f"{r[k]:.2f}" if isinstance(r[k], float)
                                                           else str(r[k]) for k in KEYS) + " |")
    return "\n".join(out)


def mean_sd(values):
    sd = f" ± {statistics.stdev(values):.2f}" if len(values) >= 2 else ""
    return f"{statistics.mean(values):.2f}{sd}"


def summary(rows, names):
    """Średnia ± odch. std. osobno dla każdej grupy (wariant i scenariusz)."""
    groups = {}
    for name, r in zip(names, rows):
        groups.setdefault(re.split(r"_seed\d+", name)[0], []).append(r)
    out = ["| grupa | przebiegi | " + " | ".join(KEYS) + " | powody odrzuceń (suma) |",
           "| --- | --- |" + " --- |" * (len(KEYS) + 1)]
    for group, rs in groups.items():
        reasons = sum((r["powody"] for r in rs), Counter())
        out.append(f"| {group} | {len(rs)} | " + " | ".join(mean_sd([r[k] for r in rs]) for k in KEYS)
                   + " | " + (", ".join(f"{c}: {n}" for c, n in reasons.most_common()) or "–") + " |")
    return "\n".join(out)


def report(run_dirs):
    rows = [metrics(Path(d) / "events.jsonl") for d in run_dirs]
    names = [Path(d).name for d in run_dirs]
    return f"{summary(rows, names)}\n\n{table(rows, names)}"


def main():
    ap = argparse.ArgumentParser(description="Metryki M1–M3 i odrzucone komendy z logów przebiegów")
    ap.add_argument("run_dirs", nargs="+")
    args = ap.parse_args()

    dirs = [d for d in args.run_dirs
            if (p := Path(d) / "events.jsonl").exists() and p.stat().st_size]
    if not dirs:
        print("Brak plików events.jsonl.")
        return
    print(report(dirs))


if __name__ == "__main__":
    main()
