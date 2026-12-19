"""SafetyAgent: deterministyczny walidator planów (wariant A i B, faza 3).

Sprawdza każdy plan z agro/plan według reguł z docs/llm.md, zanim cokolwiek trafi do
aktuatorów: schemat JSON, strefy i czasy, duration_min 1…120, najwyżej 2 zawory naraz,
limit wody, awarie urządzeń, okna no_irrigation i wiek planu. Werdykt (accept/reject
z powodami) idzie na agro/plan/verdict, zapis decyzji na agro/log/decision.

    python agents/safety_agent.py
"""
import math
from datetime import datetime

from common import PREFIX, Agent, as_minutes, main_for, parse_message

ITEM_FIELDS = {"zone", "start", "duration_min"}


def _parse_time(value):
    try:
        t = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo is None else None


def validate_plan(plan, ctx):
    """Zwraca listę powodów odrzucenia (pusta = plan bezpieczny).

    ctx: tick, sim_time, plan_tick, zones (lista), minutes, max_open, max_plan_age, horizon_h,
         schedule {zone: (pierwszy_krok, ostatni_krok + 1, minuty)} z wcześniej przyjętych planów,
         valve_fault {zone: fault}, pump_fault, tank_pct, min_tank_pct, water_left_m3, water_tick,
         flow_m3_h, windows [(zone|None, od, do)]. water_tick: tick wiadomości agro/resource/water,
         której licznik obejmuje zużycie do kroku water_tick - 1.

    Komenda wysłana w kroku t działa od kroku t+1, więc dawka startująca teraz zajmuje
    kroki t+1 … t+ceil(duration/15).
    """
    if not isinstance(plan, dict):
        return ["invalid_plan:content"]
    reasons = []
    for key, kind in (("plan_id", str), ("variant", str), ("created", str), ("items", list)):
        if key not in plan:
            reasons.append(f"missing_field:{key}")
        elif not isinstance(plan[key], kind):
            reasons.append(f"invalid_field:{key}")
    extra = set(plan) - {"plan_id", "variant", "created", "items", "rationale", "meta"}
    reasons += [f"unexpected_field:{k}" for k in sorted(extra)]
    if reasons:
        return reasons
    if plan["variant"] not in ("A", "B"):
        reasons.append(f"invalid_field:variant={plan['variant']}")
    rationale = plan.get("rationale")
    if rationale is not None and not isinstance(rationale, str):
        reasons.append("invalid_field:rationale")
    if plan["variant"] == "B" and not (isinstance(rationale, str) and rationale.strip()):
        reasons.append("missing_field:rationale")

    age = ctx["tick"] - ctx["plan_tick"] if isinstance(ctx["plan_tick"], int) else None
    if age is None:
        reasons.append("missing_field:tick")
    elif age > ctx["max_plan_age"]:
        reasons.append(f"stale_plan:{age}")

    now = datetime.fromisoformat(ctx["sim_time"])
    step_s = ctx["minutes"] * 60
    intervals = {}
    for n, item in enumerate(plan["items"]):
        where = f"items[{n}]"
        if not isinstance(item, dict):
            reasons.append(f"invalid_field:{where}")
            continue
        missing = ITEM_FIELDS - set(item)
        unexpected = set(item) - ITEM_FIELDS
        if missing or unexpected:
            reasons += [f"missing_field:{where}.{k}" for k in sorted(missing)]
            reasons += [f"unexpected_field:{where}.{k}" for k in sorted(unexpected)]
            continue
        zone, raw_dur = item["zone"], item["duration_min"]
        if zone not in ctx["zones"]:
            reasons.append(f"unknown_zone:{zone}")
            continue
        dur = as_minutes(raw_dur)
        if dur is None:
            reasons.append(f"duration_not_integer:{zone}={raw_dur}")
            continue
        if not 1 <= dur <= 120:
            reasons.append(f"duration_out_of_range:{zone}={dur}")
            continue
        start = _parse_time(item["start"])
        if start is None:
            reasons.append(f"invalid_start:{zone}")
            continue
        offset = (start - now).total_seconds()
        if offset < -step_s:
            reasons.append(f"start_in_past:{zone}")
            continue
        if offset > ctx["horizon_h"] * 3600:
            reasons.append(f"start_beyond_horizon:{zone}")
            continue
        if zone in intervals:
            reasons.append(f"duplicate_zone:{zone}")
            continue
        k = max(0, round(offset / step_s))
        first = ctx["tick"] + 1 + k
        intervals[zone] = (first, first + math.ceil(dur / ctx["minutes"]), k * ctx["minutes"], dur)
        if ctx["valve_fault"].get(zone):
            reasons.append(f"valve_fault:{zone}")
        end = start.timestamp() + dur * 60
        for wz, wa, wb in ctx["windows"]:
            if wz in (None, zone) and wa.timestamp() < end and start.timestamp() < wb.timestamp():
                reasons.append(f"no_irrigation_window:{zone}")
                break
    if not intervals:
        return reasons

    if ctx["pump_fault"]:
        reasons.append("pump_fault")
    if ctx["tank_pct"] is not None and ctx["tank_pct"] < ctx["min_tank_pct"]:
        reasons.append(f"tank_low:{ctx['tank_pct']}")

    # Nowa dawka zastępuje od kroku t+1 wcześniej przyjętą dawkę tej samej strefy
    # (ponowne open ustawia nowy czas), pozostałe przyjęte dawki trwają dalej.
    now_step = ctx["tick"] + 1
    busy = [(iv[0], iv[1]) for z, iv in ctx["schedule"].items() if z not in intervals and iv[1] > now_step]
    busy += [(a, b) for a, b, _, _ in intervals.values()]
    steps = range(now_step, max(b for _, b in busy))
    peak = max((sum(1 for a, b in busy if a <= t < b) for t in steps), default=0)
    if peak > ctx["max_open"]:
        reasons.append(f"too_many_open_valves:{peak}>{ctx['max_open']}")

    # Pobór wody zależy od czasu pracy pompy (przepływ dzieli się między zawory), więc liczymy
    # sumę minut, w których pompa pracuje dla nowych i przyjętych dawek, każdą minutę raz.
    # Licznik z agro/resource/water obejmuje zużycie do kroku water_tick - 1.
    m = ctx["minutes"]
    counted = (ctx["water_tick"] if ctx.get("water_tick") is not None else ctx["tick"] - 1) * m
    pump_min = set()
    for a, _, _, dur in intervals.values():
        pump_min.update(range(a * m, a * m + dur))
    for z, iv in ctx["schedule"].items():
        a, b = iv[0], iv[1]
        dur = iv[2] if len(iv) > 2 else (b - a) * m
        end = a * m + dur if z not in intervals else min(a * m + dur, now_step * m)
        pump_min.update(range(max(a * m, counted), end))
    need = len(pump_min) / 60 * ctx["flow_m3_h"]
    left = ctx["water_left_m3"]
    if left is not None and need > left + 1e-6:
        reasons.append(f"water_limit:{need:.1f}>{left:.1f}")
    return reasons


class SafetyAgent(Agent):
    def __init__(self, cfg, log=print):
        self.p = cfg["safety"]
        super().__init__("safety", cfg, log)
        self.subscriptions = [f"{PREFIX}/control", f"{PREFIX}/clock", f"{PREFIX}/plan", f"{PREFIX}/event",
                              f"{PREFIX}/resource/water", f"{PREFIX}/device/pump/P1/state",
                              f"{PREFIX}/device/valve/+/state"]

    def reset(self):
        self.schedule = {}
        self.valve_fault = {}
        self.pump_fault = None
        self.water = {"tank_pct": None, "water_left_today_m3": None}
        self.water_tick = None
        self.windows = []
        self.stats = {"accept": 0, "refuse": 0}

    def on_message(self, topic, data):
        parts = topic.split("/")
        if topic == f"{PREFIX}/plan":
            msg = parse_message(data, "plan")
            if msg is None:
                self.say(f"pomijam wiadomość na agro/plan bez poprawnej koperty: {str(data)[:200]}")
                return
            if self.tick is not None:
                self._judge(msg)
        elif parts[1] == "resource":
            self.water = {"tank_pct": data.get("tank_pct"), "water_left_today_m3": data.get("water_left_today_m3")}
            self.water_tick = data.get("tick")
        elif parts[1] == "device" and parts[2] == "pump":
            self.pump_fault = data.get("fault")
        elif parts[1] == "device" and parts[2] == "valve":
            self.valve_fault[parts[3]] = data.get("fault")
        elif parts[1] == "event" and data.get("no_irrigation"):
            a, b = _parse_time(data.get("from")), _parse_time(data.get("to"))
            if a and b:
                self.windows.append((data.get("zone"), a, b))

    def _judge(self, msg):
        plan = msg["content"]
        ctx = {"tick": self.tick, "sim_time": self.sim_time, "plan_tick": msg.get("tick"),
               "zones": list(self.cfg["zones"]), "minutes": self.minutes,
               "max_open": self.p["max_open_valves"], "max_plan_age": self.p["max_plan_age_ticks"],
               "horizon_h": self.p["horizon_h"], "schedule": self.schedule, "valve_fault": self.valve_fault,
               "pump_fault": self.pump_fault, "tank_pct": self.water["tank_pct"],
               "min_tank_pct": self.cfg["resource"]["min_tank_pct"],
               "water_left_m3": self.water["water_left_today_m3"], "water_tick": self.water_tick,
               "flow_m3_h": self.cfg["infrastructure"]["pump_flow_m3_h"], "windows": self.windows}
        reasons = validate_plan(plan, ctx)
        ok = not reasons
        plan_id = plan.get("plan_id") if isinstance(plan, dict) else None
        if ok:
            for item in plan["items"]:
                first = max(self.tick, self.tick_at(item["start"])) + 1
                dur = as_minutes(item["duration_min"])
                self.schedule[item["zone"]] = (first, first + math.ceil(dur / self.minutes), dur)
        self.stats["accept" if ok else "refuse"] += 1
        verdict = "accept" if ok else "refuse"
        self.send("accept" if ok else "reject", msg["from"], "verdict",
                  {"plan_id": plan_id, "verdict": verdict, "reasons": reasons},
                  msg["conversation_id"], topic=f"{PREFIX}/plan/verdict")
        meta = plan.get("meta") if isinstance(plan, dict) and isinstance(plan.get("meta"), dict) else {}
        items = plan.get("items") if isinstance(plan, dict) and isinstance(plan.get("items"), list) else []
        self.publish(f"{PREFIX}/log/decision", {
            "tick": self.tick, "sim_time": self.sim_time, "plan_id": plan_id,
            "variant": plan.get("variant") if isinstance(plan, dict) else None,
            "policy": meta.get("policy"), "verdict": verdict, "reasons": reasons, "items": len(items),
            "rationale": plan.get("rationale") if isinstance(plan, dict) else None,
            "latency_ms": meta.get("latency_ms"), "tokens_in": meta.get("tokens_in"),
            "tokens_out": meta.get("tokens_out"), "fallback": bool(meta.get("fallback"))}, qos=1)
        if ok:
            if items:
                self.say(f"akceptuję {plan_id}: {[(i['zone'], i['duration_min']) for i in items]}")
        else:
            self.notify("warning", f"odrzucam plan {plan_id}: {', '.join(reasons)}")

    def on_stop(self):
        self.say(f"koniec: zaakceptowane {self.stats['accept']}, odrzucone {self.stats['refuse']}")


def main():
    main_for(lambda args, cfg: SafetyAgent(cfg), "SafetyAgent (walidator planów)")


if __name__ == "__main__":
    main()
