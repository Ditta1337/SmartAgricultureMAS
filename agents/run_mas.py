"""Uruchamia wariant A: 12 agentów, każdy jako osobny proces z własnym klientem MQTT.

    python agents/run_mas.py                                   # tylko agenci, symulator osobno
    python agents/run_mas.py --sim -- --config simulator/scenarios/S4.json --seed 3 --days 3
    python agents/run_mas.py --set planner.decision_every_ticks=1 --sim -- --seed 1 --days 2
    python agents/run_mas.py --skip logger                     # bez wybranego agenta

Z --sim po agentach startuje simulator/sim.py z argumentami podanymi po "--".
Agenci kończą się sami po agro/control stop. Na demo można zabić jeden proces (PID
z tabeli na starcie), reszta systemu działa dalej i zgłasza brak odpowiedzi na agro/notify.
"""
import argparse
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ZONES = ("Z1", "Z2", "Z3", "Z4")

# (agent_id, plik, argumenty) w kolejności startu
AGENT_SPECS = ([(f"sensor_{z}", "sensor_agent.py", ["--zone", z]) for z in ZONES]
               + [("resource", "resource_agent.py", [])]
               + [(f"valve_{z}", "valve_agent.py", ["--zone", z]) for z in ZONES]
               + [("safety", "safety_agent.py", []), ("planner", "planner_agent.py", []),
                  ("logger", "logger_agent.py", [])])


def build_agents(cfg, skip=(), log=print, runs_dir=None):
    """Te same agenty w jednym procesie, bez MQTT (do testów)."""
    sys.path.insert(0, str(HERE))
    from logger_agent import LoggerAgent
    from planner_agent import PlannerAgent
    from resource_agent import ResourceAgent
    from safety_agent import SafetyAgent
    from sensor_agent import SensorAgent
    from valve_agent import ValveAgent

    agents = ([SensorAgent(z, cfg, log) for z in ZONES] + [ResourceAgent(cfg, log)]
              + [ValveAgent(z, cfg, log) for z in ZONES] + [SafetyAgent(cfg, log), PlannerAgent(cfg, log),
                                                             LoggerAgent(cfg, runs_dir, log)])
    return [a for a in agents if a.agent_id not in skip]


def pipe(proc, quiet):
    for line in proc.stdout:
        if not quiet or any(k in line for k in ("[warning]", "[critical]", "decyzja", "odrzucam", "błąd")):
            sys.stdout.write(line)
            sys.stdout.flush()


def main():
    argv = sys.argv[1:]
    sim_args = []
    if "--" in argv:
        i = argv.index("--")
        argv, sim_args = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description="Wariant A: klasyczny MAS jako osobne procesy")
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--set", action="append", default=[], metavar="KLUCZ=WARTOŚĆ")
    ap.add_argument("--skip", action="append", default=[], help="agent_id, którego nie uruchamiać")
    ap.add_argument("--sim", action="store_true", help="uruchom też symulator (argumenty po --)")
    ap.add_argument("--quiet", action="store_true", help="pokazuj tylko decyzje, ostrzeżenia i odrzucenia")
    ap.add_argument("--startup-delay", type=float, default=2.0)
    args = ap.parse_args(argv)

    common = ["--broker", args.broker, "--port", str(args.port), "--config", args.config]
    for s in args.set:
        common += ["--set", s]
    procs = []
    for agent_id, script, extra in AGENT_SPECS:
        if agent_id in args.skip:
            continue
        p = subprocess.Popen([sys.executable, "-u", str(HERE / script), *extra, *common],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT)
        threading.Thread(target=pipe, args=(p, args.quiet), daemon=True).start()
        procs.append((agent_id, p))
    print("Agenci wariantu A (agent_id: PID):")
    print("  " + ", ".join(f"{a}: {p.pid}" for a, p in procs), flush=True)

    def stop_all(*_):
        for _, p in procs:
            if p.poll() is None:
                p.terminate()
    signal.signal(signal.SIGTERM, lambda *a: (stop_all(), sys.exit(1)))

    try:
        if args.sim:
            time.sleep(args.startup_delay)
            sim = subprocess.run([sys.executable, str(ROOT / "simulator" / "sim.py"), *sim_args,
                                  "--broker", args.broker, "--port", str(args.port)], cwd=ROOT)
            deadline = time.time() + 5
            while time.time() < deadline and any(p.poll() is None for _, p in procs):
                time.sleep(0.1)
            alive = [a for a, p in procs if p.poll() is None]
            if alive:
                print(f"Agenci nie zakończyli się po stop: {alive}, zatrzymuję")
            stop_all()
            sys.exit(sim.returncode)
        for _, p in procs:
            p.wait()
    except KeyboardInterrupt:
        stop_all()


if __name__ == "__main__":
    main()
