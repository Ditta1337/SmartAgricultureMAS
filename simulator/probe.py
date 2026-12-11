"""Sonda walidacji: wysyła do działającego symulatora serię poprawnych i błędnych
komend i wypisuje potwierdzenia (ack). Do testów i pokazania, że symulator nie ufa
agentom. To nie jest agent: nie czyta czujników i nie podejmuje decyzji.

Użycie (przy działającym brokerze i symulatorze):
  python simulator/probe.py
"""
import argparse
import json
import threading
import time

import paho.mqtt.client as mqtt


def cases(tick):
    ok = {"agent_id": "probe", "tick": tick, "reason": "test walidacji"}
    return [
        ("pump_P1", {**ok, "value": True, "cmd_id": "p-on"}, True),
        ("valve_Z1", {**ok, "value": {"action": "open", "duration_min": 30}, "cmd_id": "v-ok"}, True),
        ("valve_Z1", b"{to nie jest json", False),
        ("valve_Z1", [1, 2, 3], False),
        ("valve_Z9", {**ok, "value": {"action": "open", "duration_min": 30}, "cmd_id": "v-zone"}, False),
        ("heater_X", {**ok, "value": True, "cmd_id": "unknown"}, False),
        ("valve_Z2", {**ok, "value": {"action": "open", "duration_min": 360}, "cmd_id": "v-range"}, False),
        ("valve_Z2", {**ok, "value": {"action": "open", "duration_min": 0}, "cmd_id": "v-zero"}, False),
        ("valve_Z2", {**ok, "value": {"action": "flood"}, "cmd_id": "v-action"}, False),
        ("valve_Z2", {**ok, "value": {"action": "open", "duration_min": "30"}, "cmd_id": "v-str"}, False),
        ("pump_P1", {**ok, "value": "on", "cmd_id": "p-str"}, False),
        ("pump_P1", {**ok, "value": 1, "cmd_id": "p-int"}, False),
        ("valve_Z3", {"value": {"action": "close"}, "agent_id": "probe", "tick": tick, "cmd_id": "no-reason"}, False),
        ("valve_Z3", {**ok, "value": {"action": "close"}, "cmd_id": "v-ok"}, False),
        ("valve_Z3", {**ok, "tick": tick + 50, "value": {"action": "close"}, "cmd_id": "future"}, False),
        ("valve_Z3", {**ok, "value": {"action": "close"}, "cmd_id": "v-close"}, True),
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    a = ap.parse_args()

    state = {"tick": None, "acks": {}}
    got_tick = threading.Event()

    def on_message(client, userdata, msg):
        data = json.loads(msg.payload)
        if msg.topic == "agro/clock":
            state["tick"] = data["tick"]
            got_tick.set()
        elif msg.topic.endswith("/ack"):
            state["acks"].setdefault(msg.topic.split("/")[2], []).append(data)

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="probe")
    c.on_message = on_message
    c.connect(a.broker, a.port)
    c.subscribe([("agro/clock", 0), ("agro/actuators/+/ack", 1)])
    c.loop_start()
    if not got_tick.wait(10):
        raise SystemExit("Brak agro/clock – czy symulator działa?")
    tick = state["tick"]
    sent = cases(tick)
    for act, payload, _ in sent:
        body = payload if isinstance(payload, bytes) else json.dumps(payload)
        c.publish(f"agro/actuators/{act}/set", body, qos=1)
    time.sleep(3)
    c.loop_stop()

    pool = {k: list(v) for k, v in state["acks"].items()}
    fails = 0
    for act, payload, expect in sent:
        ack = pool.get(act, []).pop(0) if pool.get(act) else None
        verdict = "brak ack" if ack is None else ("OK" if ack["accepted"] == expect else "NIEZGODNE")
        fails += verdict != "OK"
        shown = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False)
        print(f"[{verdict:9}] {act:9} oczekiwano accepted={expect!s:5} -> "
              f"{ack and {'accepted': ack['accepted'], 'reason': ack['reason']}}   {str(shown)[:70]}")
    print(f"\n{len(sent) - fails}/{len(sent)} zgodnych z oczekiwaniem")


if __name__ == "__main__":
    main()
