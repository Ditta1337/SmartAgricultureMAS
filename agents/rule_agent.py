"""Przykładowy agent regułowy (wariant klasyczny MAS).

Jeden proces = jeden agent. Agent zna świat tylko z wiadomości MQTT.
Reguła: włącz grzejnik, gdy w sali są ludzie i temperatura < 21 C;
wyłącz, gdy > 23 C albo sala jest pusta.

Uruchomienie (osobny terminal dla każdej sali):
  python agents/rule_agent.py --room sala_101
"""
import argparse
import json
import time

import paho.mqtt.client as mqtt

LOW_C, HIGH_C = 21.0, 23.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--room", required=True)
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    args = ap.parse_args()

    agent_id = f"rule_agent_{args.room}"
    belief = {"temp_c": None, "people": 0, "heater_on": False}
    running = {"stop": False}

    def decide(client, tick):
        if belief["temp_c"] is None:
            return  # brak danych: nic nie robimy
        want = belief["heater_on"]
        if belief["people"] > 0 and belief["temp_c"] < LOW_C:
            want = True
        elif belief["temp_c"] > HIGH_C or belief["people"] == 0:
            want = False
        if want != belief["heater_on"]:
            belief["heater_on"] = want
            cmd = {"value": want, "agent_id": agent_id, "tick": tick,
                   "reason": f"temp={belief['temp_c']:.1f}C people={belief['people']}"}
            client.publish(f"or/actuators/heater_{args.room}/set", json.dumps(cmd), qos=1)

    def on_message(client, userdata, msg):
        data = json.loads(msg.payload)
        if msg.topic == "or/control":
            if data.get("event") == "stop":
                running["stop"] = True
            return
        if msg.topic == f"or/sensors/temp_{args.room}":
            belief["temp_c"] = data["value"]
        elif msg.topic == f"or/sensors/people_{args.room}":
            belief["people"] = data["value"]
            decide(client, data["tick"])  # people przychodzi po temp w tym samym kroku

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=agent_id)
    client.on_message = on_message
    client.connect(args.broker, args.port)
    client.subscribe([(f"or/sensors/+", 0), ("or/control", 1)])
    client.loop_start()
    print(f"{agent_id} działa. Ctrl+C kończy.")
    try:
        while not running["stop"]:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
