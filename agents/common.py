"""Wspólne elementy agentów wariantu A: konfiguracja, koperta protokołu i pętla MQTT.

Każdy agent to klasa z czystą logiką: handle(temat, dane) zwraca listę
(temat, payload, qos) do opublikowania. MQTT jest tylko w run(), więc agentów
można testować bez brokera (tests/test_mas.py).
"""
import argparse
import copy
import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

PREFIX = "agro"
CONFIG_PATH = Path(__file__).with_name("config.json")
PERFORMATIVES = {"request", "agree", "refuse", "propose", "accept", "reject", "inform", "failure"}


def deep_merge(base, override):
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def parse_overrides(pairs):
    """--set planner.decision_every_ticks=1  (wartość jako JSON, a gdy się nie da – jako tekst)."""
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


def load_config(path=None, overrides=None):
    cfg = json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8"))
    return deep_merge(cfg, overrides or {})


def inbox(agent_id):
    return f"{PREFIX}/agents/{agent_id}/msg"


def topic_matches(sub, topic):
    s, t = sub.split("/"), topic.split("/")
    for i, part in enumerate(s):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(s) == len(t)


def as_minutes(value):
    """Czas w minutach jako int albo None. Przyjmuje też 60.0, odrzuca bool, NaN, nieskończoność, 60.5."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return int(value) if value == int(value) else None


def median(values):
    v = sorted(values)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


class Agent:
    """Baza agenta: zegar, start/stop przebiegu, wysyłanie kopert i powiadomień."""

    subscriptions = []

    def __init__(self, agent_id, cfg, log=print):
        self.agent_id = agent_id
        self.cfg = cfg
        self.log = log
        self.minutes = cfg.get("minutes_per_tick", 15)
        self.stopped = False
        self._out = []
        self.tick = None
        self.sim_time = None
        self.reset()

    def reset(self):
        """Czyści przekonania na początku przebiegu."""

    # --- wejście ---------------------------------------------------------------

    def handle(self, topic, data):
        self._out = []
        if not isinstance(data, dict):
            return []
        try:
            self._dispatch(topic, data)
        except Exception:
            self._out = []   # częściowo przygotowane wiadomości nie mogą wyjść z kolejną wiadomością
            raise
        out, self._out = self._out, []
        return out

    def _dispatch(self, topic, data):
        if topic == f"{PREFIX}/control":
            if data.get("event") == "start":
                self.tick = self.sim_time = None
                self.reset()
                self.say(f"start przebiegu {data.get('run_id')}")
            elif data.get("event") == "stop":
                self.stopped = True
                self.on_stop()
        elif topic == f"{PREFIX}/clock":
            self.tick, self.sim_time = data["tick"], data["sim_time"]
            self.on_clock()
        else:
            self.on_message(topic, data)

    def on_clock(self):
        pass

    def on_message(self, topic, data):
        pass

    def on_stop(self):
        pass

    # --- wyjście ---------------------------------------------------------------

    def publish(self, topic, payload, qos=0):
        self._out.append((topic, payload, qos))

    def send(self, performative, to, type_, content, conversation_id, topic=None):
        assert performative in PERFORMATIVES, performative
        self.publish(topic or inbox(to), {
            "performative": performative, "from": self.agent_id, "to": to,
            "conversation_id": conversation_id, "type": type_, "content": content,
            "tick": self.tick, "sim_time": self.sim_time}, qos=1)

    def notify(self, level, text, zone=None):
        self.say(f"[{level}] {text}")
        self.publish(f"{PREFIX}/notify", {"tick": self.tick, "sim_time": self.sim_time, "level": level,
                                          "zone": zone, "text": text[:300], "agent_id": self.agent_id}, qos=1)

    def say(self, text):
        prefix = f"tick {self.tick}: " if self.tick is not None else ""
        self.log(f"[{self.agent_id}] {prefix}{text}")

    # --- czas ------------------------------------------------------------------

    def time_at(self, tick):
        now = datetime.fromisoformat(self.sim_time)
        return (now + timedelta(minutes=self.minutes * (tick - self.tick))).isoformat()

    def tick_at(self, iso):
        delta = datetime.fromisoformat(iso) - datetime.fromisoformat(self.sim_time)
        return self.tick + round(delta.total_seconds() / 60 / self.minutes)


def parse_message(data, msg_type=None):
    """Zwraca kopertę, jeśli wygląda poprawnie (i ma podany type), inaczej None."""
    if not isinstance(data, dict) or data.get("performative") not in PERFORMATIVES:
        return None
    if not isinstance(data.get("content"), dict) or not isinstance(data.get("conversation_id"), str):
        return None
    if msg_type and data.get("type") != msg_type:
        return None
    return data


def base_parser(description):
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--broker", default="localhost")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--config", default=str(CONFIG_PATH), help="konfiguracja agentów (agents/config.json)")
    ap.add_argument("--set", action="append", metavar="KLUCZ=WARTOŚĆ",
                    help="nadpisanie konfiguracji, np. planner.decision_every_ticks=1")
    return ap


def run(agent, args):
    """Łączy agenta z brokerem i obsługuje wiadomości, aż przyjdzie agro/control stop."""
    import paho.mqtt.client as mqtt

    def on_message(client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except (ValueError, UnicodeDecodeError):
            agent.say(f"pomijam wiadomość, która nie jest JSON-em: {msg.topic}")
            return
        try:
            out = agent.handle(msg.topic, data)
        except Exception as e:
            # wyjątek w callbacku zabiłby wątek paho i agent przestałby odbierać wiadomości
            agent.say(f"błąd obsługi {msg.topic}: {e!r}")
            return
        for topic, payload, qos in out:
            client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=qos)

    def on_connect(client, userdata, flags, reason_code, properties):
        client.subscribe([(t, 1) for t in agent.subscriptions])

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{agent.agent_id}-{time.time_ns()}")
    client.on_message = on_message
    client.on_connect = on_connect
    client.connect(args.broker, args.port)
    client.loop_start()
    agent.log(f"[{agent.agent_id}] działa, czeka na symulator")
    try:
        while not agent.stopped:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    time.sleep(0.3)  # żeby ostatnie wiadomości zdążyły wyjść
    client.loop_stop()
    client.disconnect()


def main_for(factory, description, extra=None):
    """Wspólne main() procesów agentów: factory(args, cfg) -> agent."""
    ap = base_parser(description)
    if extra:
        extra(ap)
    args = ap.parse_args()
    cfg = load_config(args.config, parse_overrides(args.set))
    agent = factory(args, cfg)
    agent.log = lambda m: print(m, flush=True)
    run(agent, args)
