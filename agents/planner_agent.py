"""PlannerAgent: zbiera przekonania i prowadzi cykl decyzji (wariant A, faza 3).

Co planner.decision_every_ticks kroków:
  1. buduje przekonania z agro/zone/*/state, prognozy, wiatru, zasobów i stanu zaworów,
  2. wywołuje policy.decide(beliefs) (planner.policy: "rules"; w fazie 4 "llm"),
  3. negocjuje wodę z ResourceAgent (request -> propose/refuse -> accept/reject),
  4. proponuje plan SafetyAgentowi na agro/plan i czeka na werdykt,
  5. po akceptacji zleca dawki ValveAgentom (request irrigate) i śledzi ich odpowiedzi.

    python agents/planner_agent.py
"""
import time
from datetime import datetime, timedelta

from common import PREFIX, Agent, inbox, main_for, parse_message
from policies import make_policy

VALVE_ISSUE_TICKS = 8


class PlannerAgent(Agent):
    def __init__(self, cfg, log=print):
        self.p = cfg["planner"]
        self.policy = make_policy(self.p["policy"], cfg)
        super().__init__("planner", cfg, log)
        self.subscriptions = [f"{PREFIX}/control", f"{PREFIX}/clock", f"{PREFIX}/zone/+/state",
                              f"{PREFIX}/forecast", f"{PREFIX}/event", f"{PREFIX}/sensors/weather_wind",
                              f"{PREFIX}/resource/water", f"{PREFIX}/device/pump/P1/state",
                              f"{PREFIX}/device/valve/+/state", inbox("planner"), f"{PREFIX}/plan/verdict"]
        self.cadence = int(self.p["decision_every_ticks"])
        if self.cadence < 1:
            raise ValueError(f"planner.decision_every_ticks musi być >= 1, jest {self.cadence}")
        dose = self.p.get("dose_min") or self.cadence * self.minutes
        self.dose_min = int(min(120, max(1, dose)))

    def reset(self):
        self.zone_state = {}
        self.valve = {z: {"open": False, "fault": None} for z in self.cfg["zones"]}
        self.valve_issue = {}       # zone -> (powód, tick)
        self.valve_waiting = {}     # zone -> tick, do którego czekamy na agree
        self.pump_fault = None
        self.water = {"tank_pct": None, "water_left_today_m3": None}
        self.forecast = None
        self.wind = None
        self.windows = []
        self.cycle = None
        self.missing = set()        # strefy bez aktualnego stanu od SensorAgenta

    # --- przekonania ---------------------------------------------------------------

    def on_message(self, topic, data):
        parts = topic.split("/")
        if parts[1] == "zone" and data.get("zone") in self.cfg["zones"] and isinstance(data.get("tick"), int):
            self.zone_state[data["zone"]] = data
        elif parts[1] == "forecast":
            self.forecast = data
        elif parts[1] == "sensors" and isinstance(data.get("value"), (int, float)):
            self.wind = (data["value"], data.get("tick"))
        elif parts[1] == "resource":
            self.water = {"tank_pct": data.get("tank_pct"), "water_left_today_m3": data.get("water_left_today_m3")}
        elif parts[1] == "device" and parts[2] == "pump":
            self.pump_fault = data.get("fault")
        elif parts[1] == "device" and parts[2] == "valve" and parts[3] in self.valve:
            self.valve[parts[3]] = {"open": bool(data.get("open")), "fault": data.get("fault")}
        elif parts[1] == "event" and data.get("no_irrigation"):
            try:
                window = (data.get("zone"), datetime.fromisoformat(data["from"]), datetime.fromisoformat(data["to"]))
            except (KeyError, TypeError, ValueError):
                self.say(f"pomijam niepoprawne zdarzenie {data}")
                return
            if window[1].tzinfo is None and window[2].tzinfo is None:
                self.windows.append(window)
                self.say(f"okno no_irrigation: {window[0] or 'wszystkie strefy'} {data['from']} – {data['to']}")
        elif topic == f"{PREFIX}/plan/verdict":
            msg = parse_message(data, "verdict")
            if msg and msg.get("to") == self.agent_id:
                self._on_verdict(msg)
        elif topic == inbox(self.agent_id):
            msg = parse_message(data)
            if msg and msg["type"] == "water_budget":
                self._on_budget(msg)
            elif msg and msg["type"] == "irrigate":
                self._on_valve(msg)

    def _blocked(self, zone):
        now = datetime.fromisoformat(self.sim_time)
        end = now + timedelta(minutes=self.dose_min + self.minutes)
        return any(z in (None, zone) and a < end and now < b for z, a, b in self.windows)

    def beliefs(self):
        zones = {}
        for zid, zc in self.cfg["zones"].items():
            st = self.zone_state.get(zid, {})
            issue = self.valve_issue.get(zid)
            fault = self.valve[zid]["fault"] or (issue[0] if issue else None)
            zones[zid] = {
                "vwc": st.get("vwc_pct"), "quality": st.get("quality"), "source": st.get("source"),
                "fault": st.get("fault"), "state_age": self.tick - st["tick"] if st else None,
                "irrigating": self.valve[zid]["open"], "valve_fault": fault, "blocked": self._blocked(zid),
                "irrigation": zc["irrigation"], "theta_stress": zc["theta_stress"], "theta_fc": zc["theta_fc"],
                "start": zc["start"], "stop": zc["stop"], "priority": zc["priority"], "crop": zc["crop"],
            }
        fc = None
        if self.forecast and self.tick - self.forecast.get("tick", -99) <= 8:
            fc = {"rain_mm_6h": self.forecast["rain_mm"][0], "rain_prob_6h": self.forecast["rain_prob"][0],
                  "rain_mm_24h": self.forecast["rain_mm"][1], "rain_prob_24h": self.forecast["rain_prob"][1],
                  "rain_mm_48h": self.forecast["rain_mm"][2], "rain_prob_48h": self.forecast["rain_prob"][2],
                  "text": self.forecast.get("text", "")}
        wind = self.wind[0] if self.wind and self.tick - (self.wind[1] or -99) <= 4 else None
        return {"tick": self.tick, "sim_time": self.sim_time, "hour": datetime.fromisoformat(self.sim_time).hour,
                "dose_min": self.dose_min, "zones": zones, "forecast": fc, "wind_m_s": wind,
                "resources": {"pump_fault": self.pump_fault, **self.water}}

    # --- cykl decyzji ----------------------------------------------------------------

    def on_clock(self):
        if self.tick > self.p["max_state_age_ticks"]:
            for zid in self.cfg["zones"]:
                st = self.zone_state.get(zid)
                old = st is None or self.tick - st["tick"] > self.p["max_state_age_ticks"]
                if old and zid not in self.missing:
                    self.missing.add(zid)
                    self.notify("warning", f"brak stanu strefy {zid} od sensor_{zid}, nie nawadniam tej strefy", zid)
                elif not old and zid in self.missing:
                    self.missing.discard(zid)
                    self.notify("info", f"sensor_{zid} znowu publikuje stan strefy", zid)
        for zid, (reason, t) in list(self.valve_issue.items()):
            if self.tick - t > VALVE_ISSUE_TICKS:
                del self.valve_issue[zid]
        for zid, deadline in list(self.valve_waiting.items()):
            if self.tick > deadline:
                del self.valve_waiting[zid]
                self.valve_issue[zid] = ("agent_unresponsive", self.tick)
                self.notify("warning", f"valve_{zid} nie odpowiada na zlecenie dawki", zid)
        if self.cycle and self.tick > self.cycle["deadline"]:
            who = {"resource": "resource", "safety": "safety"}[self.cycle["stage"]]
            self.notify("critical" if who == "safety" else "warning",
                        f"{who} nie odpowiada (rozmowa {self.cycle['conv']}), cykl przerwany bez wykonania")
            if self.cycle["stage"] == "safety" and self.cycle.get("offer"):
                self.send("reject", "resource", "water_budget", {"plan_id": self.cycle["plan_id"], "items": [],
                                                                 "reason": "brak werdyktu Safety"}, self.cycle["conv"])
            self.cycle = None
        if self.cycle is None and self.tick % self.cadence == 0:
            self._start_cycle()

    def _start_cycle(self):
        t0 = time.perf_counter()
        decision = self.policy.decide(self.beliefs())
        latency = int((time.perf_counter() - t0) * 1000)
        conv = f"c-{self.cfg['variant']}-{self.tick}"
        self.cycle = {"conv": conv, "attempt": 1, "decision": decision, "latency_ms": latency, "offer": None}
        items = decision["items"]
        self.say(f"decyzja: {decision['rationale']}")
        if not items:
            self._propose([])
            return
        n = min(len(items), self.p["max_open_valves"])
        flow = self.cfg["infrastructure"]["pump_flow_m3_h"]
        request = [{"zone": i["zone"], "duration_min": i["duration_min"], "priority": i["priority"],
                    "volume_m3": round(flow * i["duration_min"] / 60 / n, 3)} for i in items]
        self.cycle.update(stage="resource", deadline=self.tick + self.p["reply_timeout_ticks"])
        self.send("request", "resource", "water_budget", {"items": request}, conv)

    def _on_budget(self, msg):
        c = self.cycle
        if not c or c["stage"] != "resource" or msg["conversation_id"] != c["conv"]:
            return
        content = msg["content"]
        if msg["performative"] == "refuse":
            self.notify("warning", f"resource odmówił wody: {content.get('reason')}")
            self._propose([], extra=f"resource: {content.get('reason')}")
            return
        if msg["performative"] != "propose":
            return
        granted = {i["zone"]: i["duration_min"] for i in content.get("items", [])}
        c["offer"] = granted
        items = [dict(i, duration_min=granted[i["zone"]]) for i in c["decision"]["items"] if i["zone"] in granted]
        cut = [i["zone"] for i in c["decision"]["items"] if i["zone"] not in granted
               or granted[i["zone"]] < i["duration_min"]]
        extra = f"resource ograniczył {','.join(cut)}: {content.get('reason')}" if cut else None
        self._propose(items, extra=extra)

    def _propose(self, items, extra=None):
        c = self.cycle
        c["plan_id"] = f"p-{self.cfg['variant']}-{self.tick}-{c['attempt']}"
        c["items"] = [{"zone": i["zone"], "start": i["start"], "duration_min": i["duration_min"]} for i in items]
        rationale = c["decision"]["rationale"] + (f" | {extra}" if extra else "")
        c["plan"] = {"plan_id": c["plan_id"], "variant": self.cfg["variant"], "created": self.sim_time,
                     "items": c["items"], "rationale": rationale,
                     "meta": {"policy": self.policy.name, "latency_ms": c["latency_ms"],
                              "tokens_in": None, "tokens_out": None, "fallback": False}}
        c.update(stage="safety", deadline=self.tick + self.p["reply_timeout_ticks"])
        self.send("propose", "safety", "plan", c["plan"], c["conv"], topic=f"{PREFIX}/plan")

    def _on_verdict(self, msg):
        c = self.cycle
        content = msg["content"]
        if not c or c["stage"] != "safety" or content.get("plan_id") != c.get("plan_id"):
            return
        if msg["performative"] == "accept":
            self._execute()
            return
        reasons = content.get("reasons", [])
        self.say(f"plan {c['plan_id']} odrzucony: {reasons}")
        bad = {r.split(":")[1].split("=")[0] for r in reasons if ":" in r}
        keep = [i for i in c["items"] if i["zone"] not in bad]
        zone_only = all(":" in r and r.split(":")[1].split("=")[0] in self.cfg["zones"] for r in reasons)
        if c["attempt"] == 1 and keep and zone_only:
            c["attempt"] = 2
            self._propose(keep, extra=f"poprawka po odrzuceniu: {', '.join(reasons)}")
            return
        self.notify("warning", f"Safety odrzucił plan {c['plan_id']}: {', '.join(reasons)}; w tym cyklu nie nawadniam")
        if c.get("offer"):
            self.send("reject", "resource", "water_budget",
                      {"plan_id": c["plan_id"], "items": [], "reason": "plan odrzucony przez Safety"}, c["conv"])
        self.cycle = None

    def _execute(self):
        c = self.cycle
        self.cycle = None
        if not c["items"]:
            return
        self.send("accept", "resource", "water_budget", {"plan_id": c["plan_id"], "items": c["items"],
                                                         "reason": "plan zaakceptowany przez Safety"}, c["conv"])
        notes = c["decision"]["notes"]
        for item in c["items"]:
            zid = item["zone"]
            self.valve_waiting[zid] = self.tick + self.p["reply_timeout_ticks"]
            self.send("request", f"valve_{zid}", "irrigate",
                      {"plan_id": c["plan_id"], **item, "reason": f"{c['plan_id']}: {notes.get(zid, '')}"[:300]},
                      c["conv"])

    def _on_valve(self, msg):
        content = msg["content"]
        zid = content.get("zone")
        if zid not in self.valve:
            return
        perf = msg["performative"]
        if perf in ("agree", "refuse"):
            self.valve_waiting.pop(zid, None)
        if perf == "refuse":
            self.valve_issue[zid] = (content.get("reason") or "refused", self.tick)
            self.say(f"valve_{zid} odmówił: {content.get('reason')}")
        elif perf == "failure":
            self.valve_issue[zid] = (content.get("reason") or "failure", self.tick)
            self.notify("warning", f"dawka w {zid} nie wykonana: {content.get('reason')}", zid)
        elif perf == "inform":
            self.valve_issue.pop(zid, None)


def main():
    main_for(lambda args, cfg: PlannerAgent(cfg), "PlannerAgent (moduł decyzyjny z planner.policy)")


if __name__ == "__main__":
    main()
