"""
Przebiegi idą po kolei (wspólny broker) i trafiają do runs/eval_<wariant>_<scenariusz>_<dni>d_seed<N>.
Ponowne uruchomienie z tymi samymi parametrami nadpisuje te katalogi.

Użycie (broker: docker compose up -d; bez innych działających agentów i symulatorów):
  python eval/run_eval.py                                        # wszystko: S1–S5, 14 dni, 5 seedów
  python eval/run_eval.py --variants mas regulowy brak           # wariant A, agent z fazy 2, bez nawadniania
  python eval/run_eval.py --scenarios S1 S4 S5                   # wybrane scenariusze
  python eval/run_eval.py --variants brak                        # bez brokera
  python eval/run_eval.py --scenarios S4 --seeds 1 2 --days 2    # szybka próba
"""
import argparse
import importlib.util
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

from summarize import report

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"

SCENARIOS = ["S1", "S2", "S3", "S4", "S5"]

# Wariant -> procesy agentów (każdy kończy się sam po {"event": "stop"}).
# Pusta lista = punkt odniesienia bez nawadniania, symulator działa wtedy bez brokera.
# mas = wariant A: run_mas.py startuje 12 procesów i kończy się razem z nimi.
VARIANTS = {
    "brak": [],
    "regulowy": [["agents/rule_agent.py"]],
    "mas": [["agents/run_mas.py", "--quiet"]],
}

# run_mas startuje 12 klientów MQTT; 2 s bywa za mało na spokojną subskrypcję.
STARTUP_S = {"mas": 3.0}
STOP_S = {"mas": 20.0}


def check_run(run_dir, with_agents):
    """Zwraca opis problemu albo None, gdy przebieg nadaje się do tabeli."""
    events = [json.loads(line) for line in
              (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    if not events or events[-1]["type"] != "run_end":
        return "brak run_end (przebieg przerwany)"
    start, end = events[0], events[-1]
    if end["interrupted"] or end["ticks_done"] != start["ticks"]:
        return f"przerwany po {end['ticks_done']}/{start['ticks']} krokach"
    if end.get("sync_timeouts"):
        return f"sync_timeouts={end['sync_timeouts']} (wynik niepowtarzalny)"
    if with_agents and not any(e["type"] == "command" for e in events):
        return "agenci nie wysłali żadnej komendy"
    return None


def run_one(variant, scenario, seed, days):
    """Jeden przebieg. Zwraca (katalog, problem albo None)."""
    run_dir = RUNS / f"eval_{variant}_{scenario}_{days}d_seed{seed}"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "events.jsonl").unlink(missing_ok=True)  # po błędzie startu nie czytamy starego logu
    sim = [sys.executable, "simulator/sim.py", "--config", f"simulator/scenarios/{scenario}.json",
           "--seed", str(seed), "--days", str(days), "--tick-real-seconds", "0",
           "--runs-dir", str(RUNS), "--run-id", run_dir.name,
           "--sync" if VARIANTS[variant] else "--offline"]
    agents = []
    with (run_dir / "procesy.log").open("w", encoding="utf-8") as log:
        try:
            for cmd in VARIANTS[variant]:
                agents.append(subprocess.Popen([sys.executable, *cmd], cwd=ROOT, stdout=log, stderr=log))
            if agents:
                time.sleep(STARTUP_S.get(variant, 2.0))  # agenci muszą zasubskrybować tematy przed startem
            if any(a.poll() is not None for a in agents):
                return run_dir, "agent zakończył się przed startem, zob. procesy.log"
            if subprocess.run(sim, cwd=ROOT, stdout=log, stderr=log).returncode:
                return run_dir, "błąd symulatora, zob. procesy.log"
            for a in agents:
                try:
                    if a.wait(timeout=STOP_S.get(variant, 10.0)):
                        return run_dir, "agent zakończył się błędem, zob. procesy.log"
                except subprocess.TimeoutExpired:
                    return run_dir, "agent nie zakończył się po stop"
        finally:
            for a in agents:
                if a.poll() is None:
                    a.kill()
                    a.wait()
    return run_dir, check_run(run_dir, bool(agents))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    ap.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=SCENARIOS)
    ap.add_argument("--seeds", nargs="+", type=int, default=[1, 2, 3, 4, 5])
    ap.add_argument("--days", type=int, default=14)
    args = ap.parse_args()

    if any(VARIANTS[v] for v in args.variants):
        if importlib.util.find_spec("paho") is None:
            sys.exit("Brak paho-mqtt w tym Pythonie. Uruchom: source .venv/bin/activate "
                     "(albo pip install -r requirements.txt)")
        try:
            socket.create_connection(("localhost", 1883), timeout=3).close()
        except OSError:
            sys.exit("Brak brokera MQTT na localhost:1883. Uruchom: docker compose up -d")

    plan = [(v, sc, s) for v in args.variants for sc in args.scenarios for s in args.seeds]
    good, bad = [], []
    for i, (variant, scenario, seed) in enumerate(plan, 1):
        t0 = time.monotonic()
        run_dir, problem = run_one(variant, scenario, seed, args.days)
        print(f"[{i}/{len(plan)}] {run_dir.name}: {problem or 'OK'} ({time.monotonic() - t0:.0f} s)",
              file=sys.stderr, flush=True)
        if problem:
            bad.append(f"- {run_dir.name}: {problem}")
        else:
            good.append(run_dir)

    if good:
        print(report(good))
    if bad:
        print("\n**Przebiegi pominięte w tabeli:**\n\n" + "\n".join(bad))
        sys.exit(1)


if __name__ == "__main__":
    main()
