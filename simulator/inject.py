"""Wstrzykiwanie awarii i zmiana zakłóceń na żywo (panel operatora / demo).

Wysyła specyfikację na temat sim/inject i czeka na potwierdzenie z sim/inject/ack.
Symulator stosuje ją na początku najbliższego kroku i zapisuje w logu prawdy.

Przykłady:
  python simulator/inject.py pump_offline --duration-h 6
  python simulator/inject.py valve_offline --target valve_Z2
  python simulator/inject.py sensor_stuck --target soil_vwc_Z3
  python simulator/inject.py sensor_offline --target weather_rain --duration-ticks 8
  python simulator/inject.py phantom_forecast --in-h 10 --mm 12   # fałszywa prognoza opadu
  python simulator/inject.py set device_delay enabled=true max_ticks=2
  python simulator/inject.py clear --target all
  python simulator/inject.py noise --sigma 4 --scale 3
  python simulator/inject.py set dropout prob=0.3 enabled=true
  python simulator/inject.py pause | resume
  python simulator/inject.py speed 0.1
  python simulator/inject.py raw '{"type": "pump_offline", "duration_ticks": 24}'
"""
import argparse
import json
import threading

import paho.mqtt.client as mqtt

FAULTS = ["pump_offline", "valve_offline", "sensor_stuck", "sensor_offline"]


def build_spec(a):
    if a.kind in FAULTS:
        spec = {"type": a.kind}
        if a.target:
            spec["target"] = a.target
        if a.duration_ticks is not None:
            spec["duration_ticks"] = a.duration_ticks
        if a.duration_h is not None:
            spec["duration_h"] = a.duration_h
        return spec
    if a.kind == "phantom_forecast":
        spec = {"type": "phantom_forecast", "in_h": a.in_h, "mm": a.mm}
        if a.duration_h is not None:
            spec["duration_h"] = a.duration_h
        return spec
    if a.kind == "clear":
        return {"type": "clear", "target": a.target or "all"}
    if a.kind == "noise":
        params = {"enabled": True}
        if a.sigma is not None:
            params["vwc_sigma"] = a.sigma
        if a.scale is not None:
            params["scale"] = a.scale
        return {"type": "set_disturbance", "name": "sensor_noise", "params": params}
    if a.kind == "set":
        name, *pairs = a.args
        return {"type": "set_disturbance", "name": name,
                "params": {k: json.loads(v) for k, v in (p.split("=", 1) for p in pairs)}}
    if a.kind in ("pause", "resume"):
        return {"type": a.kind}
    if a.kind == "speed":
        return {"type": "set_speed", "tick_real_seconds": float(a.args[0])}
    if a.kind == "raw":
        return json.loads(a.args[0])
    raise SystemExit(f"nieznany rodzaj: {a.kind}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=FAULTS + ["phantom_forecast", "clear", "noise", "set",
                                              "pause", "resume", "speed", "raw"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--target")
    ap.add_argument("--duration-ticks", type=int)
    ap.add_argument("--duration-h", type=float)
    ap.add_argument("--sigma", type=float, help="σ szumu wilgotności [p.p.]")
    ap.add_argument("--scale", type=float, help="mnożnik σ pozostałych czujników")
    ap.add_argument("--in-h", type=float, default=6.0, help="phantom_forecast: za ile godzin 'opad'")
    ap.add_argument("--mm", type=float, default=12.0, help="phantom_forecast: zapowiadany opad [mm]")
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--timeout", type=float, default=5.0)
    a = ap.parse_args()
    spec = build_spec(a)

    got = threading.Event()

    def on_message(client, userdata, msg):
        ack = json.loads(msg.payload)
        if ack.get("spec") == spec:
            print(json.dumps(ack, ensure_ascii=False))
            got.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_message = on_message
    client.connect(a.broker, a.port)
    client.subscribe("sim/inject/ack", qos=1)
    client.loop_start()
    client.publish("sim/inject", json.dumps(spec), qos=1)
    if not got.wait(a.timeout):
        print(f"Brak potwierdzenia w {a.timeout} s (czy symulator działa?). Wysłano: {json.dumps(spec)}")
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
