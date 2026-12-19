"""ResourceAgent: woda i pompa P1 (wariant A, faza 3).

Rozdziela wodę między dawki, o które prosi Planner (rozmowa water_budget):
  * wody wystarczy -> propose ze wszystkimi dawkami,
  * wody mało (limit dobowy) -> propose tylko dla strefy o najwyższym priorytecie,
    skróconej do tylu minut pracy pompy, ile zostało (cały przepływ dla jednej strefy),
  * awaria pompy, pusty zbiornik, wyczerpany limit -> refuse z powodem.
Po accept rezerwuje wodę i włącza pompę; wyłącza ją, gdy nic nie jest otwarte ani zaplanowane.

    python agents/resource_agent.py
"""
import math
import uuid
from datetime import datetime

from common import PREFIX, Agent, as_minutes, inbox, main_for, parse_message

BACKOFF_REASONS = {"tank_low", "daily_limit_reached", "device_fault"}
MIN_DOSE_MIN = 15


class ResourceAgent(Agent):
    def __init__(self, cfg, log=print):
        self.p = cfg["resource"]
        self.flow = cfg["infrastructure"]["pump_flow_m3_h"]
        super().__init__("resource", cfg, log)
        self.subscriptions = [f"{PREFIX}/control", f"{PREFIX}/clock", f"{PREFIX}/resource/water",
                              f"{PREFIX}/device/pump/P1/state", f"{PREFIX}/device/valve/+/state",
                              f"{PREFIX}/actuators/pump_P1/ack", inbox("resource")]
        self.session = uuid.uuid4().hex[:6]
        self.counter = 0

    def reset(self):
        self.water = {"tank_pct": None, "water_left_today_m3": None}
        self.water_tick = None
        self.pump = {"on": False, "fault": None}
        self.valves = {}
        self.offers = {}
        self.reservations = {}    # conversation_id -> (pierwszy krok, ostatni krok + 1, minuty pompy)
        self.pending = {}         # cmd_id -> (wartość, tick)
        self.backoff_until = -1
        self.backoff_reason = None
        self.limit_warned = False

    def on_message(self, topic, data):
        parts = topic.split("/")
        if parts[1] == "resource":
            self.water = {"tank_pct": data.get("tank_pct"), "water_left_today_m3": data.get("water_left_today_m3")}
            self.water_tick = data.get("tick")
            left = self.water["water_left_today_m3"]
            if left is not None and left <= 0 and not self.limit_warned:
                self.limit_warned = True
                self.notify("warning", f"wyczerpany dobowy limit wody ({data.get('limit_today_m3')} m³)")
            elif left is not None and left > 0:
                self.limit_warned = False
        elif parts[1] == "device" and parts[2] == "pump":
            fault = data.get("fault")
            if fault != self.pump["fault"]:
                self.notify("critical" if fault else "info",
                            f"pompa P1: awaria ({fault})" if fault else "pompa P1 znowu sprawna")
            self.pump = {"on": bool(data.get("on")), "fault": fault}
        elif parts[1] == "device" and parts[2] == "valve":
            self.valves[parts[3]] = bool(data.get("open"))
        elif parts[1] == "actuators":
            self._on_ack(data)
        elif topic == inbox(self.agent_id):
            msg = parse_message(data, "water_budget")
            if msg and self.tick is not None:
                self._on_budget(msg)

    # --- negocjacja wody ---------------------------------------------------------------

    def _reserved_m3(self):
        # kroki przyjętych dawek, których licznik wody jeszcze nie obejmuje
        m = self.minutes
        counted = (self.water_tick if self.water_tick is not None else self.tick - 1) * m
        pump_min = {x for a, _, dur in self.reservations.values() for x in range(max(a * m, counted), a * m + dur)}
        return len(pump_min) / 60 * self.flow

    def _on_budget(self, msg):
        conv, perf, content = msg["conversation_id"], msg["performative"], msg["content"]
        if perf == "accept":
            self._reserve(conv, content)
            return
        if perf == "reject":
            self.offers.pop(conv, None)
            return
        if perf != "request":
            return
        items = [dict(i, duration_min=as_minutes(i.get("duration_min"))) for i in content.get("items", [])
                 if isinstance(i, dict) and i.get("zone") and as_minutes(i.get("duration_min"))]
        refuse = None
        if not items:
            refuse = "empty_request"
        elif self.pump["fault"]:
            refuse = f"pump_fault:{self.pump['fault']}"
        elif self.water["tank_pct"] is not None and self.water["tank_pct"] < self.p["min_tank_pct"]:
            refuse = f"tank_low:{self.water['tank_pct']}"
        elif self.tick < self.backoff_until:
            refuse = f"pump_backoff:{self.backoff_reason}"
        if refuse is None:
            left = self.water["water_left_today_m3"]
            avail = math.inf if left is None else max(0.0, left - self._reserved_m3())
            need_min = max(i["duration_min"] for i in items)
            ration = self.p.get("ration_factor")
            if ration and left is not None:
                # Limit dobowy rozkładamy na resztę doby: na ten cykl najwyżej ration_factor razy
                # równy podział, żeby woda nie skończyła się przed popołudniem.
                now = datetime.fromisoformat(self.sim_time)
                hours_left = max(need_min / 60, 24 - now.hour - now.minute / 60)
                avail = min(avail, avail * ration * (need_min / 60) / hours_left)
            pump_min = avail / self.flow * 60
            if pump_min >= need_min:
                granted = [(i["zone"], i["duration_min"]) for i in items]
                reason = "wody wystarczy" if left is None else f"wody wystarczy ({avail:.1f} m³ do końca doby)"
            elif pump_min >= MIN_DOSE_MIN:
                top = max(items, key=lambda i: i.get("priority", 0))
                granted = [(top["zone"], int(min(top["duration_min"], pump_min)))]
                minutes = granted[0][1]
                reason = (f"na ten cykl {minutes / 60 * self.flow:.1f} m³ ({minutes} min pompy): cały przepływ dla "
                          f"{top['zone']} (najwyższy priorytet)")
            else:
                refuse = f"no_water:{avail:.1f}"
        if refuse:
            self.say(f"odmawiam wody ({conv}): {refuse}")
            self.send("refuse", msg["from"], "water_budget",
                      {"items": [], "water_left_today_m3": self.water["water_left_today_m3"],
                       "tank_pct": self.water["tank_pct"], "reason": refuse}, conv)
            return
        out = [{"zone": z, "duration_min": d, "volume_m3": round(self.flow * d / 60 / len(granted), 3)}
               for z, d in granted]
        self.offers[conv] = out
        self.send("propose", msg["from"], "water_budget",
                  {"items": out, "water_left_today_m3": self.water["water_left_today_m3"],
                   "tank_pct": self.water["tank_pct"], "reason": reason}, conv)

    def _reserve(self, conv, content):
        self.offers.pop(conv, None)
        durs = [as_minutes(i.get("duration_min")) for i in content.get("items", []) if isinstance(i, dict)]
        durs = [d for d in durs if d]
        if not durs:
            return
        items = content["items"]
        first = self.tick + 1
        self.reservations[conv] = (first, first + math.ceil(max(durs) / self.minutes), max(durs))
        zones = ",".join(i["zone"] for i in items)
        # wyłączenie wysłane w tym samym kroku cofamy nowym włączeniem (symulator wykona je po kolei)
        if (not self.pump["on"] or self._pending_value(False)) and not self._pending_value(True):
            self._pump(True, f"{content.get('plan_id')}: nawadnianie {zones}")

    # --- pompa ---------------------------------------------------------------------------

    def _pending_value(self, value):
        return any(v == value for v, _ in self.pending.values())

    def _pump(self, value, reason):
        self.counter += 1
        cmd_id = f"resource-{self.session}-{self.counter}"
        self.pending[cmd_id] = (value, self.tick)
        self.say(f"pump_P1 <- {value} ({reason})")
        self.publish(f"{PREFIX}/actuators/pump_P1/set", {"value": value, "agent_id": self.agent_id,
                                                         "tick": self.tick, "reason": reason[:300],
                                                         "cmd_id": cmd_id}, qos=1)

    def _on_ack(self, ack):
        cmd = self.pending.pop(ack.get("cmd_id"), None)
        if cmd is None:
            return
        value = cmd[0]
        if ack.get("accepted"):
            self.pump["on"] = value
            return
        reason = ack.get("reason")
        if value and str(reason or "").split(":")[0] in BACKOFF_REASONS:
            self.backoff_until = (self.tick or 0) + self.p["pump_backoff_ticks"]
            self.backoff_reason = reason
            self.notify("warning", f"symulator odrzucił włączenie pompy: {reason}; "
                                   f"nie próbuję przez {self.p['pump_backoff_ticks']} kroki")
        else:
            self.say(f"pump_P1 {value} odrzucone: {reason}")

    def on_clock(self):
        self.reservations = {c: r for c, r in self.reservations.items() if r[1] > self.tick - 1}
        self.pending = {k: v for k, v in self.pending.items() if v[1] >= self.tick - 4}
        busy = any(self.valves.values()) or any(b > self.tick for _, b, _ in self.reservations.values())
        if self.pump["on"] and not self.pump["fault"] and not busy and not self.pending:
            self._pump(False, "brak otwartych zaworów i zaplanowanych dawek")


def main():
    main_for(lambda args, cfg: ResourceAgent(cfg), "ResourceAgent (woda i pompa P1)")


if __name__ == "__main__":
    main()
