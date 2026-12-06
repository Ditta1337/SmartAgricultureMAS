"""Szkielet symulatora środowiska (przykład: ogrzewanie dwóch sal).

Zastąpcie model w klasie Environment własnym modelem z fazy 1.
Niezmienne zasady szkieletu:
  * ten sam seed  -> ten sam przebieg środowiska,
  * każdy krok i każda akcja trafia do runs/<run_id>/events.jsonl,
  * komunikacja z agentami wyłącznie przez broker MQTT (contracts/api.md).

Uruchomienie:
  python simulator/sim.py --config simulator/config.json --seed 3
"""
import argparse
import json
import random
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt

TOPIC_SENSOR = "or/sensors/{sensor_id}"
TOPIC_ACTUATOR_SET = "or/actuators/+/set"
TOPIC_CLOCK = "or/clock"
TOPIC_CONTROL = "or/control"


class Environment:
    """Przykładowy model: temperatura i obecność osób w salach, grzejnik on/off."""

    def __init__(self, cfg, rng):
        self.cfg = cfg
        self.rng = rng
        self.rooms = {
            r: {"temp_c": cfg["initial_temp_c"], "people": 0, "heater_on": False}
            for r in cfg["rooms"]
        }

    def apply_action(self, actuator_id, value):
        """actuator_id: heater_<room>, value: true/false. Zwraca (ok, powód)."""
        if not actuator_id.startswith("heater_"):
            return False, "unknown_actuator"
        room = actuator_id[len("heater_"):]
        if room not in self.rooms:
            return False, "unknown_room"
        if not isinstance(value, bool):
            return False, "value_must_be_bool"
        self.rooms[room]["heater_on"] = value
        return True, "ok"

    def step(self):
        occ = self.cfg["occupancy"]
        for st in self.rooms.values():
            if self.rng.random() < occ["enter_prob"] and st["people"] < occ["max_people"]:
                st["people"] += self.rng.randint(1, 5)
            if st["people"] > 0 and self.rng.random() < occ["leave_prob"]:
                st["people"] = max(0, st["people"] - self.rng.randint(1, 5))
            loss = 0.02 * (st["temp_c"] - self.cfg["outside_temp_c"])
            gain = (0.6 if st["heater_on"] else 0.0) + 0.01 * st["people"]
            st["temp_c"] += gain - loss

    def sensor_readings(self):
        """Odczyty z szumem i gubieniem próbek. Zwraca listę (sensor_id, true, measured, unit)."""
        noise = self.cfg["noise"]
        out = []
        for room, st in self.rooms.items():
            for sid, true_val, sd, unit in (
                (f"temp_{room}", st["temp_c"], noise["temp_sd_c"], "C"),
                (f"people_{room}", st["people"], 0.0, "count"),
            ):
                if self.rng.random() < noise["dropout_prob"]:
                    measured = None  # próbka zgubiona
                else:
                    measured = true_val + self.rng.gauss(0, sd) if sd else true_val
                out.append((sid, true_val, measured, unit))
        return out

    def state(self):
        return json.loads(json.dumps(self.rooms))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="simulator/config.json")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--run-id")
    ap.add_argument("--runs-dir", default="runs")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.seed is not None:
        cfg["seed"] = args.seed
    run_id = args.run_id or f"seed{cfg['seed']}_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir = Path(args.runs_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    log = (run_dir / "events.jsonl").open("w", encoding="utf-8")
    log_lock = threading.Lock()

    rng = random.Random(cfg["seed"])
    env = Environment(cfg, rng)
    pending = []  # akcje odebrane między krokami
    pending_lock = threading.Lock()
    sim_time = datetime.fromisoformat(cfg["start_time"])
    tick = 0

    def write(event):
        with log_lock:
            log.write(json.dumps(event, ensure_ascii=False) + "\n")

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload)
        except json.JSONDecodeError:
            payload = {"_raw": msg.payload.decode("utf-8", "replace")}
        actuator_id = msg.topic.split("/")[2]
        with pending_lock:
            pending.append((actuator_id, payload))

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"simulator-{run_id}")
    client.on_message = on_message
    client.connect(args.broker, args.port)
    client.subscribe(TOPIC_ACTUATOR_SET, qos=1)
    client.loop_start()
    time.sleep(0.5)
    client.publish(TOPIC_CONTROL, json.dumps({"event": "start", "run_id": run_id}), qos=1)
    time.sleep(0.5)

    write({"type": "run_start", "run_id": run_id, "seed": cfg["seed"]})
    for tick in range(cfg["ticks"]):
        with pending_lock:
            actions, pending[:] = list(pending), []
        for actuator_id, payload in actions:
            ok, reason = env.apply_action(actuator_id, payload.get("value"))
            write({"type": "action", "tick": tick, "sim_time": sim_time.isoformat(),
                   "actuator": actuator_id, "payload": payload, "accepted": ok, "reason": reason})

        env.step()
        write({"type": "state", "tick": tick, "sim_time": sim_time.isoformat(), "state": env.state()})
        client.publish(TOPIC_CLOCK, json.dumps({"tick": tick, "sim_time": sim_time.isoformat()}))
        for sid, true_val, measured, unit in env.sensor_readings():
            msg = {"tick": tick, "sim_time": sim_time.isoformat(), "value": measured, "unit": unit}
            if measured is not None:
                client.publish(TOPIC_SENSOR.format(sensor_id=sid), json.dumps(msg))
            write({"type": "sensor", "tick": tick, "sensor": sid, "true": true_val, "measured": measured})

        sim_time += timedelta(minutes=cfg["minutes_per_tick"])
        time.sleep(cfg["tick_real_seconds"])

    client.publish(TOPIC_CONTROL, json.dumps({"event": "stop", "run_id": run_id}), qos=1)
    write({"type": "run_end", "run_id": run_id, "ticks": cfg["ticks"]})
    time.sleep(0.3)
    client.loop_stop()
    client.disconnect()
    log.close()
    print(f"Zapisano: {run_dir / 'events.jsonl'}")


if __name__ == "__main__":
    main()
