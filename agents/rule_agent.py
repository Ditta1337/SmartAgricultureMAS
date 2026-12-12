"""Prosty agent regułowy nawadniania (wariant A, faza 2).

Agent zna świat tylko z wiadomości `agro/#` (contracts/api.md). Dla każdej strefy
działa histereza: gdy wilgotność spadnie poniżej progu START, agent włącza pompę
i otwiera zawór na --duration minut. Otwarcie ponawia, dopóki strefa nie dojdzie
do progu STOP. Nie nawadnia przy awarii, braku wody i w oknach `no_irrigation`.

    python agents/rule_agent.py
    python agents/rule_agent.py --duration 30 --max-open 1 --zones Z1,Z3
"""
import argparse
import json
import math
import time
import uuid
from datetime import datetime, timedelta

PREFIX = "agro"
ZONES = ("Z1", "Z2", "Z3", "Z4")
MINUTES_PER_TICK = 15

# (START, STOP) w p.p.: mniej więcej theta_stress + 3 i theta_fc - 2 z parametrów upraw z fazy 1
THRESHOLDS = {
    "Z1": (23.0, 30.0),
    "Z2": (24.0, 30.0),
    "Z3": (14.0, 16.0),
    "Z4": (20.0, 26.0),
}
SMOOTH_SAMPLES = 4
MAX_READING_AGE = 8
PENDING_TIMEOUT = 4
PUMP_BACKOFF_TICKS = 4
PUMP_BACKOFF_REASONS = {"tank_low", "daily_limit_reached", "device_fault"}
MIN_TANK_PCT = 5.0


class IrrigationAgent:
    """Logika bez MQTT: handle(temat, dane) zwraca listę (temat, payload, qos) do wysłania."""

    def __init__(self, agent_id="rule_agent", duration_min=60, max_open=2, zones=ZONES,
                 thresholds=None, log=print):
        if not 1 <= duration_min <= 120:
            raise ValueError("duration_min poza zakresem 1…120")
        self.agent_id = agent_id
        self.duration_min = int(duration_min)
        self.max_open = int(max_open)
        self.zones = tuple(zones)
        self.thresholds = {**THRESHOLDS, **(thresholds or {})}
        self.log = log
        self.session = uuid.uuid4().hex[:8]
        self.counter = 0
        self.stopped = False
        self.reset()

    def reset(self):
        self.tick = None
        self.sim_time = None
        self.pump = {"on": False, "fault": None}
        self.water = {"tank_pct": None, "water_left_today_m3": None}
        self.valves = {z: {"open": False, "fault": None} for z in self.zones}
        self.valve_until = {z: None for z in self.zones}  # tick, w którym zawór sam się zamknie
        self.readings = {z: [] for z in self.zones}
        self.needs = {z: False for z in self.zones}
        self.windows = []
        self.pending = {}  # cmd_id -> komenda czekająca na ack
        self.pump_backoff_until = -1
        self.last_note = None

    def handle(self, topic, data):
        parts = topic.split("/")
        if len(parts) < 2 or parts[0] != PREFIX or not isinstance(data, dict):
            return []
        kind = parts[1]
        if kind == "control":
            if data.get("event") == "start":
                self.reset()
                self.log(f"[{self.agent_id}] start przebiegu {data.get('run_id')}")
            elif data.get("event") == "stop":
                self.stopped = True
                self.log(f"[{self.agent_id}] stop przebiegu {data.get('run_id')}")
        elif kind == "clock":
            self.tick, self.sim_time = data["tick"], data["sim_time"]
            return self.decide()
        elif kind == "sensors" and len(parts) == 3 and parts[2].startswith("soil_vwc_"):
            zone = parts[2][len("soil_vwc_"):]
            if zone in self.readings and isinstance(data.get("value"), (int, float)):
                # opóźnione odczyty przychodzą z oryginalnym tickiem, więc sortujemy
                buf = self.readings[zone]
                buf.append((data["tick"], float(data["value"])))
                buf.sort(key=lambda r: r[0])
                del buf[:-SMOOTH_SAMPLES]
        elif kind == "device" and parts[2:4] == ["pump", "P1"]:
            self.pump = {"on": bool(data.get("on")), "fault": data.get("fault")}
        elif kind == "device" and len(parts) == 5 and parts[2] == "valve":
            zone = parts[3]
            if zone in self.valves:
                self.valves[zone] = {"open": bool(data.get("open")), "fault": data.get("fault")}
                if not data.get("open"):
                    self.valve_until[zone] = None
        elif kind == "resource" and parts[2:] == ["water"]:
            self.water = {"tank_pct": data.get("tank_pct"),
                          "water_left_today_m3": data.get("water_left_today_m3")}
        elif kind == "event" and data.get("no_irrigation"):
            self._add_window(data)
        elif kind == "actuators" and len(parts) == 4 and parts[3] == "ack":
            self._on_ack(parts[2], data)
        return []

    def _add_window(self, event):
        zone = event.get("zone")
        try:
            start = datetime.fromisoformat(event["from"])
            end = datetime.fromisoformat(event["to"])
        except (KeyError, TypeError, ValueError):
            start = end = None
        # sim_time nie ma strefy czasowej, więc daty ze strefą też odrzucamy
        if start is None or start.tzinfo or end.tzinfo or not (zone is None or zone in self.valves):
            self.log(f"[{self.agent_id}] pomijam niepoprawne zdarzenie: {event}")
            return
        self.windows.append((zone, start, end))
        self.log(f"[{self.agent_id}] okno bez nawadniania: strefa {zone or 'wszystkie'} {start} – {end}")

    def _on_ack(self, actuator, ack):
        cmd = self.pending.pop(ack.get("cmd_id"), None)
        if cmd is None:
            return  # ack cudzej komendy
        value = cmd["value"]
        if ack.get("accepted"):
            if actuator == "pump_P1":
                self.pump["on"] = value
            else:
                zone = actuator[len("valve_"):]
                opened = value["action"] == "open"
                self.valves[zone]["open"] = opened
                self.valve_until[zone] = (ack["tick"] + math.ceil(value["duration_min"] / MINUTES_PER_TICK)
                                          if opened else None)
            return
        reason = ack.get("reason")
        self.log(f"[{self.agent_id}] tick {ack.get('tick')}: {actuator} {value} ODRZUCONE: {reason}")
        if actuator == "pump_P1":
            if value and reason in PUMP_BACKOFF_REASONS:
                self.pump_backoff_until = (self.tick or 0) + PUMP_BACKOFF_TICKS
        elif reason == "device_fault":
            self.valves[actuator[len("valve_"):]]["fault"] = "offline"
        elif reason == "pump_off":
            self.pump["on"] = False

    def vwc(self, zone):
        recent = [v for t, v in self.readings[zone] if t >= self.tick - MAX_READING_AGE]
        return sum(recent) / len(recent) if recent else None

    def blocked(self, zone):
        # blokujemy też wtedy, gdy zawór otwarty teraz byłby jeszcze otwarty w oknie oprysku
        now = datetime.fromisoformat(self.sim_time)
        end = now + timedelta(minutes=self.duration_min + MINUTES_PER_TICK)
        return any(z in (None, zone) and w_from < end and now < w_to for z, w_from, w_to in self.windows)

    def _pending_action(self, actuator):
        return next((c["value"] for c in self.pending.values() if c["actuator"] == actuator), None)

    def _valve_busy(self, zone):
        action = self._pending_action(f"valve_{zone}")
        if action:
            return action["action"] == "open"
        # Stan zaworu z tego kroku przychodzi dopiero po agro/clock. Jeśli zawór zamknie się,
        # zanim komenda wejdzie w życie (krok t+1), traktujemy go jako wolny i otwieramy
        # od razu, bez dwóch kroków przerwy.
        until = self.valve_until[zone]
        return self.valves[zone]["open"] and (until is None or self.tick + 1 < until)

    def _water_ok(self):
        tank, left = self.water["tank_pct"], self.water["water_left_today_m3"]
        return (tank is None or tank >= MIN_TANK_PCT) and (left is None or left > 0)

    def _cmd(self, actuator, value, reason):
        self.counter += 1
        # symulator przyjmuje cmd_id do 64 znaków; ucinamy z przodu, żeby licznik został
        cmd_id = f"{self.agent_id}-{self.session}-{self.counter}"[-64:]
        self.pending[cmd_id] = {"actuator": actuator, "value": value, "tick": self.tick}
        self.log(f"[{self.agent_id}] tick {self.tick}: {actuator} <- {json.dumps(value)} ({reason})")
        payload = {"value": value, "agent_id": self.agent_id, "tick": self.tick,
                   "reason": reason, "cmd_id": cmd_id}
        return (f"{PREFIX}/actuators/{actuator}/set", payload, 1)

    def _note(self, text):
        if text != self.last_note:
            self.last_note = text
            if text:
                self.log(f"[{self.agent_id}] tick {self.tick}: {text}")

    def decide(self):
        self.pending = {k: c for k, c in self.pending.items() if c["tick"] >= self.tick - PENDING_TIMEOUT}
        out = []
        vwc = {z: self.vwc(z) for z in self.zones}
        for z in self.zones:
            if vwc[z] is None:
                continue
            start, stop = self.thresholds[z]
            if vwc[z] < start:
                self.needs[z] = True
            elif vwc[z] >= stop:
                self.needs[z] = False

        for z in self.zones:
            v = self.valves[z]
            if v["fault"] or self._pending_action(f"valve_{z}") or not self._valve_busy(z):
                continue
            if self.blocked(z):
                out.append(self._cmd(f"valve_{z}", {"action": "close"}, f"{z}: okno no_irrigation"))
            elif not self.needs[z] and vwc[z] is not None:
                out.append(self._cmd(f"valve_{z}", {"action": "close"},
                                     f"{z} vwc={vwc[z]:.1f} >= {self.thresholds[z][1]} (stop)"))

        candidates = [z for z in self.zones
                      if self.needs[z] and vwc[z] is not None and not self.blocked(z)
                      and not self.valves[z]["fault"] and not self._valve_busy(z)
                      and not self._pending_action(f"valve_{z}")]
        # najpierw strefy najbardziej poniżej swojego progu (względnie do szerokości histerezy)
        candidates.sort(key=lambda z: (vwc[z] - self.thresholds[z][0])
                        / (self.thresholds[z][1] - self.thresholds[z][0]))
        slots = max(0, self.max_open - sum(self._valve_busy(z) for z in self.zones))

        if candidates and slots:
            waiting = sorted(candidates)
            if self.pump["fault"]:
                self._note(f"pompa P1 ma awarię ({self.pump['fault']}), nie nawadniam {waiting}")
            elif not self._water_ok():
                self._note(f"brak wody (zbiornik {self.water['tank_pct']}%, "
                           f"zostało {self.water['water_left_today_m3']} m³), nie nawadniam {waiting}")
            elif self.tick < self.pump_backoff_until:
                self._note(f"czekam po odrzuceniu pompy, nie nawadniam {waiting}")
            else:
                self._note(None)
                chosen = candidates[:slots]
                # pompa i zawory w jednej partii działają, bo symulator wykonuje pompę pierwszą
                if not self.pump["on"] and not self._pending_action("pump_P1"):
                    out.append(self._cmd("pump_P1", True, f"nawadnianie stref {','.join(chosen)}"))
                for z in chosen:
                    start, stop = self.thresholds[z]
                    out.append(self._cmd(f"valve_{z}", {"action": "open", "duration_min": self.duration_min},
                                         f"{z} vwc={vwc[z]:.1f}: nawadniam do {stop} (start < {start})"))
                return out

        any_needed = any(self.needs[z] and not self.blocked(z) for z in self.zones)
        any_open = any(self._valve_busy(z) for z in self.zones)
        if (self.pump["on"] and not self.pump["fault"] and not any_needed and not any_open
                and self._pending_action("pump_P1") is None):
            out.append(self._cmd("pump_P1", False, "żadna strefa nie potrzebuje wody"))
        return out


def main():
    ap = argparse.ArgumentParser(description="Prosty agent regułowy nawadniania (wariant A)")
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--agent-id", default="rule_agent")
    ap.add_argument("--duration", type=int, default=60, help="czas otwarcia zaworu [min], 1…120")
    ap.add_argument("--max-open", type=int, default=2, help="maks. liczba naraz otwartych zaworów")
    ap.add_argument("--zones", default=",".join(ZONES), help="obsługiwane strefy, np. Z1,Z3")
    args = ap.parse_args()

    import paho.mqtt.client as mqtt

    zones = [z.strip() for z in args.zones.split(",") if z.strip()]
    agent = IrrigationAgent(args.agent_id, args.duration, args.max_open, zones,
                            log=lambda m: print(m, flush=True))

    def on_message(client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except (ValueError, UnicodeDecodeError):
            return
        try:
            commands = agent.handle(msg.topic, data)
        except Exception as e:
            # wyjątek w callbacku zabiłby wątek paho i agent przestałby odbierać wiadomości
            print(f"[{agent.agent_id}] błąd obsługi {msg.topic}: {e!r}", flush=True)
            return
        for topic, payload, qos in commands:
            client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)

    def on_connect(client, userdata, flags, reason_code, properties):
        subs = [(f"{PREFIX}/clock", 0), (f"{PREFIX}/control", 1),
                (f"{PREFIX}/device/pump/P1/state", 0), (f"{PREFIX}/device/valve/+/state", 0),
                (f"{PREFIX}/resource/water", 0), (f"{PREFIX}/event", 1),
                (f"{PREFIX}/actuators/+/ack", 1)]
        subs += [(f"{PREFIX}/sensors/soil_vwc_{z}", 0) for z in zones]
        client.subscribe(subs)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{args.agent_id}-{agent.session}")
    client.on_message = on_message
    client.on_connect = on_connect
    client.connect(args.broker, args.port)
    client.loop_start()
    print(f"{args.agent_id} działa (strefy {','.join(zones)}), czeka na symulator. Ctrl+C kończy.", flush=True)
    try:
        while not agent.stopped:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    time.sleep(0.3)  # żeby ostatnie wiadomości zdążyły wyjść
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()
