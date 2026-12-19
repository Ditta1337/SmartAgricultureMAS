"""ValveAgent: wykonuje dawki w jednej strefie (wariant A, faza 3).

Przyjmuje zlecenia irrigate od Plannera (agree/refuse), w chwili startu wysyła komendę
do symulatora i raportuje wynik (inform/failure). Na odrzucenie reaguje według powodu:
device_error i pump_off ponawia najwyżej valve.max_retries razy, przy device_fault
oznacza zawór jako niesprawny, przy błędach formatu nie ponawia wcale. Sam zamyka
zawór, gdy zaczyna się okno no_irrigation z agro/event.

    python agents/valve_agent.py --zone Z1
"""
import uuid
from datetime import datetime

from common import PREFIX, Agent, as_minutes, inbox, main_for, parse_message

RETRY_REASONS = {"device_error", "pump_off", "stale_command", "tick_in_future"}
ACK_TIMEOUT_TICKS = 4


class ValveAgent(Agent):
    def __init__(self, zone, cfg, log=print):
        self.zone = zone
        self.actuator = f"valve_{zone}"
        super().__init__(f"valve_{zone}", cfg, log)
        self.subscriptions = [f"{PREFIX}/control", f"{PREFIX}/clock", f"{PREFIX}/device/valve/{zone}/state",
                              f"{PREFIX}/actuators/{self.actuator}/ack", f"{PREFIX}/event", inbox(self.agent_id)]
        self.session = uuid.uuid4().hex[:6]
        self.counter = 0

    def reset(self):
        self.open = False
        self.fault = None
        self.windows = []
        self.job = None
        self.pending = {}   # cmd_id -> (job albo None dla zamknięcia, tick)

    def on_message(self, topic, data):
        parts = topic.split("/")
        if parts[1] == "device":
            self.open = bool(data.get("open"))
            if data.get("fault") != self.fault:
                self.say(f"stan zaworu: {data.get('fault') or 'sprawny'}")
            self.fault = data.get("fault")
        elif parts[1] == "event" and data.get("no_irrigation") and data.get("zone") in (None, self.zone):
            try:
                a, b = datetime.fromisoformat(data["from"]), datetime.fromisoformat(data["to"])
            except (KeyError, TypeError, ValueError):
                return
            if a.tzinfo is None and b.tzinfo is None:
                self.windows.append((a, b))
        elif parts[1] == "actuators":
            self._on_ack(data)
        elif topic == inbox(self.agent_id):
            msg = parse_message(data, "irrigate")
            if msg and msg["performative"] == "request" and self.tick is not None:
                self._on_request(msg)

    def _in_window(self, start, minutes):
        end = start.timestamp() + minutes * 60
        return any(a.timestamp() < end and start.timestamp() < b.timestamp() for a, b in self.windows)

    def _on_request(self, msg):
        c, conv = msg["content"], msg["conversation_id"]
        reply = {"plan_id": c.get("plan_id"), "zone": self.zone}
        dur = as_minutes(c.get("duration_min"))
        try:
            start = datetime.fromisoformat(c.get("start"))
        except (TypeError, ValueError):
            start = None
        refuse = None
        if c.get("zone") != self.zone:
            refuse = f"wrong_zone:{c.get('zone')}"
        elif dur is None or not 1 <= dur <= 120:
            refuse = f"duration_out_of_range:{c.get('duration_min')}"
        elif start is None:
            refuse = "invalid_start"
        elif self.fault:
            refuse = f"valve_fault:{self.fault}"
        elif self._in_window(start, dur):
            refuse = "no_irrigation_window"
        if refuse:
            self.say(f"odmawiam dawki {c.get('plan_id')}: {refuse}")
            self.send("refuse", msg["from"], "irrigate", {**reply, "reason": refuse}, conv)
            return
        self.send("agree", msg["from"], "irrigate", {**reply, "reason": None}, conv)
        self.job = {"plan_id": c.get("plan_id"), "conv": conv, "to": msg["from"], "duration": dur,
                    "start_tick": self.tick_at(c["start"]),
                    "reason": str(c.get("reason") or c.get("plan_id") or "dawka z planu"),
                    "retries": 0, "sent": False}
        if self.job["start_tick"] <= self.tick:
            self._send_open()

    def _command(self, value, reason, job):
        self.counter += 1
        cmd_id = f"{self.agent_id}-{self.session}-{self.counter}"
        self.pending[cmd_id] = (job, self.tick)
        self.say(f"{self.actuator} <- {value} ({reason})")
        self.publish(f"{PREFIX}/actuators/{self.actuator}/set", {"value": value, "agent_id": self.agent_id,
                                                                 "tick": self.tick, "reason": reason[:300],
                                                                 "cmd_id": cmd_id}, qos=1)

    def _send_open(self):
        # Ponowienie nie może wyjść poza czas, który zatwierdził Safety: otwieramy tylko na
        # pozostałą część dawki i jeszcze raz sprawdzamy okno no_irrigation.
        job = self.job
        late = max(0, self.tick - job["start_tick"])
        remaining = job["duration"] - late * self.minutes
        reason = None
        if remaining < 1:
            reason = "slot_expired"
        elif self._in_window(datetime.fromisoformat(self.sim_time), remaining + self.minutes):
            reason = "no_irrigation_window"
        if reason:
            self.say(f"dawka {job['plan_id']} nie wykonana: {reason}")
            self.send("failure", job["to"], "irrigate", {"plan_id": job["plan_id"], "zone": self.zone,
                                                         "cmd_id": None, "reason": reason}, job["conv"])
            self.job = None
            return
        job["sent"] = True
        self._command({"action": "open", "duration_min": remaining}, job["reason"], job)

    def _on_ack(self, ack):
        entry = self.pending.pop(ack.get("cmd_id"), None)
        if entry is None or entry[0] is None:
            return
        job = entry[0]
        reply = {"plan_id": job["plan_id"], "zone": self.zone, "cmd_id": ack.get("cmd_id")}
        if ack.get("accepted"):
            self.send("inform", job["to"], "irrigate", {**reply, "reason": None}, job["conv"])
            if self.job is job:
                self.job = None
            return
        reason = ack.get("reason")
        code = str(reason or "").split(":")[0]   # od kontraktu v3 symulatora: "kod:pole=wartość (podpowiedź)"
        if code in RETRY_REASONS and job["retries"] < self.cfg["valve"]["max_retries"] and self.job is job:
            job["retries"] += 1
            job["sent"] = False
            self.say(f"odrzucone ({reason}), ponowię w następnym kroku ({job['retries']}/"
                     f"{self.cfg['valve']['max_retries']})")
            return
        if code == "device_fault":
            self.fault = "offline"
        self.say(f"dawka {job['plan_id']} nie wykonana: {reason}")
        self.send("failure", job["to"], "irrigate", {**reply, "reason": reason}, job["conv"])
        if self.job is job:
            self.job = None

    def on_clock(self):
        for cmd_id, (job, t) in list(self.pending.items()):
            if self.tick - t > ACK_TIMEOUT_TICKS:
                del self.pending[cmd_id]
                if job is not None:
                    self.send("failure", job["to"], "irrigate", {"plan_id": job["plan_id"], "zone": self.zone,
                                                                 "cmd_id": cmd_id, "reason": "no_ack"}, job["conv"])
                    if self.job is job:
                        self.job = None
        now = datetime.fromisoformat(self.sim_time)
        if self.open and not self.fault and self._in_window(now, self.minutes):
            if not any(j is None for j, _ in self.pending.values()):
                self.job = None
                self._command({"action": "close"}, "zaczyna się okno no_irrigation", None)
            return
        if self.job and not self.job["sent"] and self.tick >= self.job["start_tick"]:
            self._send_open()


def main():
    main_for(lambda args, cfg: ValveAgent(args.zone, cfg), "ValveAgent jednej strefy",
             lambda ap: ap.add_argument("--zone", required=True, choices=["Z1", "Z2", "Z3", "Z4"]))


if __name__ == "__main__":
    main()
