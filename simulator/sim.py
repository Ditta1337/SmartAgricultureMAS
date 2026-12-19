"""Symulator pola Smart Agriculture MAS (faza 2).

Świat projektu: generuje odczyty czujników, prognozę, stan pompy/zaworów i zbiornika,
przyjmuje i waliduje komendy agentów, wstrzykuje zakłócenia i zapisuje prawdziwy
stan świata do runs/<run_id>/events.jsonl (agenci tego pliku nie widzą).

Zasady:
  * ten sam seed + ta sama konfiguracja -> ten sam przebieg (zegar symulacji, osobne
    strumienie losowe dla pogody, prognozy, szumu czujników i awarii urządzeń),
  * komunikacja z agentami wyłącznie przez MQTT w formatach z contracts/api.md,
  * każda komenda jest sprawdzana i potwierdzana (ack) albo odrzucana z powodem.

Uruchomienie:
    python simulator/sim.py --seed 3
    python simulator/sim.py --config simulator/scenarios/S5.json --seed 7
    python simulator/sim.py --set disturbances.dropout.prob=0.2 --set days=2
    python simulator/sim.py --offline --tick-real-seconds 0      # bez brokera
    python simulator/sim.py --sync --tick-real-seconds 0         # krok, gdy agenci skończą
"""
import argparse
import hashlib
import json
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import load_config  # noqa: E402
from world import World  # noqa: E402

PREFIX = "agro"
TOPIC_ACT_SET = f"{PREFIX}/actuators/+/set"
TOPIC_INJECT = "sim/inject"
TOPIC_INJECT_ACK = "sim/inject/ack"
TOPIC_TRUTH = "sim/truth"
# Tematy agro/, które publikuje sam symulator. W trybie sync wszystko inne na agro/# to
# aktywność agentów (wiadomości między agentami, plany, komendy).
SIM_TOPIC_PREFIXES = tuple(f"{PREFIX}/{t}" for t in (
    "clock", "control", "sensors/", "forecast", "resource/", "device/", "event"))


def is_agent_topic(topic):
    if topic.startswith(f"{PREFIX}/actuators/"):
        return topic.endswith("/set")
    return topic.startswith(f"{PREFIX}/") and not topic.startswith(SIM_TOPIC_PREFIXES)


def parse_overrides(pairs):
    """--set a.b.c=wartość  (wartość jako JSON, a gdy się nie da – jako tekst)."""
    out = {}
    for pair in pairs or []:
        key, _, raw = pair.partition("=")
        try:
            val = json.loads(raw)
        except ValueError:
            val = raw
        node = out
        parts = key.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = val
    return out


class Runner:
    def __init__(self, args):
        overrides = parse_overrides(args.set)
        if args.seed is not None:
            overrides["seed"] = args.seed
        if args.days is not None:
            overrides["days"] = args.days
        if args.tick_real_seconds is not None:
            overrides["tick_real_seconds"] = args.tick_real_seconds
        if args.sync:
            overrides.setdefault("sync", {})["enabled"] = True
        self.cfg = load_config(args.config, overrides)
        self.world = World(self.cfg)
        self.offline = args.offline
        self.tick_real_seconds = float(self.cfg.get("tick_real_seconds", 0.5))
        sync = self.cfg.get("sync", {})
        self.sync = bool(sync.get("enabled")) and not self.offline
        self.sync_idle_s = float(sync.get("idle_ms", 50)) / 1000
        self.sync_max_s = float(sync.get("max_ms", 5000)) / 1000
        self.sync_timeouts = 0
        self.last_activity = 0.0
        self.truth_mqtt = bool(self.cfg.get("truth_mqtt", True)) and not self.offline
        self.run_id = args.run_id or (f"{self.world.scenario}_seed{self.cfg['seed']}_"
                                      f"{datetime.now():%Y%m%d_%H%M%S}")
        self.run_dir = Path(args.runs_dir) / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        cfg_text = json.dumps(self.cfg, indent=2, ensure_ascii=False)
        (self.run_dir / "config.json").write_text(cfg_text, encoding="utf-8")
        self.cfg_hash = hashlib.sha256(cfg_text.encode()).hexdigest()[:12]
        self.log = (self.run_dir / "events.jsonl").open("w", encoding="utf-8", buffering=1)

        self.lock = threading.Lock()
        self.commands = []     # (actuator_id, raw bytes, nr kolejny)
        self.injections = []
        self.arrival = 0
        self.paused = False
        self.stop = False
        self.client = None
        if not self.offline:
            self._connect(args.broker, args.port)

    # --- MQTT -------------------------------------------------------------

    def _connect(self, broker, port):
        import paho.mqtt.client as mqtt
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"simulator-{self.run_id}")
        self.client.on_message = self._on_message
        self.client.connect(broker, port)
        # W trybie sync jedna subskrypcja agro/# (bez nakładania się z .../set, żeby broker
        # nie dostarczał komend podwójnie).
        main_sub = (f"{PREFIX}/#", 1) if self.sync else (TOPIC_ACT_SET, 1)
        self.client.subscribe([main_sub, (TOPIC_INJECT, 1)])
        self.client.loop_start()

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        if topic != TOPIC_INJECT and not is_agent_topic(topic):
            return  # echo własnych publikacji (tryb sync)
        with self.lock:
            self.arrival += 1
            self.last_activity = time.monotonic()
            if topic == TOPIC_INJECT:
                self.injections.append((msg.payload, self.arrival))
            elif topic.startswith(f"{PREFIX}/actuators/"):
                parts = topic.split("/")
                if len(parts) == 4:
                    self.commands.append((parts[2], msg.payload, self.arrival))

    def _wait_for_agents(self):
        """Tryb sync: czekaj, aż agenci przestaną publikować (cisza przez idle_ms), maks. max_ms.
        Każdy przeskok w łańcuchu agentów (Sensor -> Planner -> Safety -> Valve) odnawia ciszę,
        więc cała decyzja zdąży wejść w ten sam krok niezależnie od obciążenia komputera."""
        start = time.monotonic()
        with self.lock:
            self.last_activity = start
        while True:
            time.sleep(0.002)
            now = time.monotonic()
            with self.lock:
                idle = now - self.last_activity
            if idle >= self.sync_idle_s:
                return now - start
            if now - start >= self.sync_max_s:
                self.sync_timeouts += 1
                if self.sync_timeouts in (1, 10, 100):
                    print(f"[tick {self.world.tick}] sync: agenci nie ucichli w {self.sync_max_s} s "
                          f"(przekroczeń: {self.sync_timeouts})", flush=True)
                return now - start

    def publish(self, topic, payload, qos=0):
        if self.client:
            self.client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)

    def write(self, rec):
        self.log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if self.truth_mqtt and rec["type"] != "state":
            self.publish(f"{TOPIC_TRUTH}/event", rec)

    # --- wstrzyknięcia na żywo ------------------------------------------------

    def _handle_injection(self, raw):
        w = self.world
        try:
            spec = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            spec, ok, reason, recs = None, False, "invalid_json", []
        else:
            t = spec.get("type") if isinstance(spec, dict) else None
            if t in ("pause", "resume"):
                self.paused = t == "pause"
                ok, reason = True, None
                recs = [{"type": "runner", "tick": w.tick, "sim_time": w.sim_time(), "action": t}]
            elif t == "set_speed":
                v = spec.get("tick_real_seconds")
                ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 60
                reason = None if ok else "tick_real_seconds_out_of_range"
                if ok:
                    self.tick_real_seconds = float(v)
                recs = []
            else:
                ok, reason, recs = w.inject(spec, source="live")
        for r in recs:
            self.write(r)
        if not ok:
            self.write({"type": "inject_rejected", "tick": w.tick, "sim_time": w.sim_time(),
                        "spec": spec, "reason": reason})
        self.publish(TOPIC_INJECT_ACK, {"tick": w.tick, "sim_time": w.sim_time(), "spec": spec,
                                        "accepted": ok, "reason": reason}, qos=1)
        print(f"[tick {w.tick}] wstrzyknięcie {spec}: {'OK' if ok else 'ODRZUCONE: ' + str(reason)}", flush=True)

    # --- pętla ------------------------------------------------------------

    def run(self):
        w = self.world
        wall_start = time.time()
        self.write({"type": "run_start", "run_id": self.run_id, "seed": self.cfg["seed"],
                    "scenario": w.scenario, "ticks": w.n_ticks, "config_sha": self.cfg_hash,
                    "wall_time": datetime.now().isoformat(timespec="seconds"),
                    "phantom_forecasts": w.weather.phantom_events})
        if self.client:
            time.sleep(float(self.cfg.get("startup_delay_s", 1.0)))
            self.publish(f"{PREFIX}/control", {"event": "start", "run_id": self.run_id}, qos=1)
        print(f"Symulacja {self.run_id}: {w.n_ticks} kroków, scenariusz {w.scenario}, seed {self.cfg['seed']}",
              flush=True)

        while w.tick < w.n_ticks and not self.stop:
            if self.paused:
                with self.lock:
                    injections, self.injections = self.injections, []
                for raw, _ in injections:
                    self._handle_injection(raw)
                time.sleep(0.1)
                continue
            with self.lock:
                injections, self.injections = self.injections, []
                commands, self.commands = self.commands, []
            for rec in w.begin_tick():
                self.write(rec)
            for raw, _ in injections:
                self._handle_injection(raw)
            # Pompa przed zaworami: "włącz pompę" + "otwórz zawór" w jednym kroku działa
            # niezależnie od kolejności nadejścia wiadomości.
            commands.sort(key=lambda c: (c[0] != "pump_P1", c[0], c[2]))
            for actuator_id, raw, _ in commands:
                ack, rec = w.handle_command(actuator_id, raw)
                self.write(rec)
                self.publish(f"{PREFIX}/actuators/{actuator_id}/ack", ack, qos=1)
            out, recs = w.observe()
            for rec in recs:
                self.write(rec)
            if self.truth_mqtt:
                self.publish(f"{TOPIC_TRUTH}/state", recs[-1])
            for topic, payload, qos in out:
                self.publish(f"{PREFIX}/{topic}", payload, qos)
            w.step()
            # Krok trwa co najmniej tick_real_seconds; w trybie sync także do ciszy u agentów.
            waited = self._wait_for_agents() if self.sync else 0.0
            if self.tick_real_seconds > waited:
                time.sleep(self.tick_real_seconds - waited)

        self.publish(f"{PREFIX}/control", {"event": "stop", "run_id": self.run_id}, qos=1)
        self.write({"type": "run_end", "run_id": self.run_id, "ticks_done": w.tick,
                    "interrupted": self.stop, "used_total_m3": round(w.used_total, 3),
                    "sync": self.sync, "sync_timeouts": self.sync_timeouts,
                    "wall_time": datetime.now().isoformat(timespec="seconds"),
                    "wall_seconds": round(time.time() - wall_start, 1)})
        self.log.close()
        if self.client:
            time.sleep(0.3)
            self.client.loop_stop()
            self.client.disconnect()
        print(f"Zapisano: {self.run_dir / 'events.jsonl'}")


def main():
    ap = argparse.ArgumentParser(description="Symulator pola Smart Agriculture MAS")
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.json")))
    ap.add_argument("--seed", type=int)
    ap.add_argument("--days", type=int, help="długość przebiegu w dniach symulacji")
    ap.add_argument("--tick-real-seconds", type=float, help="ile sekund rzeczywistych trwa 1 krok")
    ap.add_argument("--set", action="append", metavar="KLUCZ=WARTOŚĆ",
                    help="nadpisanie konfiguracji, np. disturbances.dropout.prob=0.2 (można wiele razy)")
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--run-id")
    ap.add_argument("--runs-dir", default="runs")
    ap.add_argument("--offline", action="store_true", help="bez brokera MQTT (test modelu i powtarzalności)")
    ap.add_argument("--sync", action="store_true",
                    help="tryb synchroniczny: następny krok dopiero, gdy agenci ucichną (sync.idle_ms, sync.max_ms)")
    args = ap.parse_args()

    runner = Runner(args)

    def on_sigint(*_):
        runner.stop = True
    signal.signal(signal.SIGINT, on_sigint)
    runner.run()


if __name__ == "__main__":
    main()
