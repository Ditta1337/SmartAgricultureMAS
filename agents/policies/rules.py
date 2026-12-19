"""Reguły wariantu A: progi z histerezą, okno nocne, prognoza deszczu, wiatr, priorytet stref."""


class RulesPolicy:
    name = "rules"

    def __init__(self, cfg):
        self.cfg = cfg
        self.r = cfg["rules"]

    def _night(self, hour):
        a, b = self.r["night_from_h"], self.r["night_to_h"]
        return hour >= a or hour < b

    def decide(self, beliefs):
        r = self.r
        notes, cands = {}, []
        res = beliefs["resources"]
        if res["pump_fault"]:
            return {"items": [], "rationale": "pompa P1 w awarii, nie nawadniam", "notes": {}}
        if res["water_left_today_m3"] is not None and res["water_left_today_m3"] <= 0:
            return {"items": [], "rationale": "wyczerpany dobowy limit wody", "notes": {}}

        night = self._night(beliefs["hour"])
        fc = beliefs["forecast"]
        rain_coming = fc is not None and fc["rain_mm_24h"] >= r["rain_skip_mm"] and fc["rain_prob_24h"] >= r["rain_skip_prob"]
        wind = beliefs["wind_m_s"]

        for zid, b in beliefs["zones"].items():
            if b["vwc"] is None or b["state_age"] is None or b["state_age"] > self.cfg["planner"]["max_state_age_ticks"]:
                notes[zid] = "brak aktualnego stanu strefy, nie nawadniam"
                continue
            if b["blocked"]:
                notes[zid] = "okno no_irrigation"
                continue
            if b["valve_fault"]:
                notes[zid] = f"zawór niedostępny ({b['valve_fault']})"
                continue
            vwc, start, stop, stress = b["vwc"], b["start"], b["stop"], b["theta_stress"]
            sprinkler = b["irrigation"] == "sprinkler"
            if vwc < start:
                why = f"vwc={vwc:.1f} < {start}"
            elif b["irrigating"] and vwc < stop:
                why = f"vwc={vwc:.1f}, dolewam do {stop}"
            elif night and sprinkler and vwc < start + r["night_boost_pp"]:
                why = f"noc: zraszanie z wyprzedzeniem, vwc={vwc:.1f}"
            else:
                continue
            critical = vwc < stress + r["critical_margin_pp"]
            if rain_coming and not critical:
                notes[zid] = (f"vwc={vwc:.1f}, ale prognoza {fc['rain_mm_24h']} mm "
                              f"(p={fc['rain_prob_24h']}) w 24 h, czekam na deszcz")
                continue
            if sprinkler and not night and wind is not None and wind > r["wind_max_sprinkler_m_s"] and not critical:
                notes[zid] = f"vwc={vwc:.1f}, ale wiatr {wind:.1f} m/s znosi zraszanie, czekam na noc"
                continue
            if b["quality"] != "ok":
                why += f" ({b['source']}, {b['fault'] or b['quality']})"
            score = b["priority"] * (stop - vwc) / max(0.1, stop - stress) + (1.0 if critical else 0.0)
            cands.append((score, zid, why + (" [krytycznie]" if critical else "")))

        cands.sort(reverse=True)
        limit = self.cfg["planner"]["max_open_valves"]
        items = []
        for score, zid, why in cands[:limit]:
            notes[zid] = why
            items.append({"zone": zid, "start": beliefs["sim_time"], "duration_min": beliefs["dose_min"],
                          "priority": round(score, 3)})
        for _, zid, why in cands[limit:]:
            notes[zid] = why + f"; czeka (maks. {limit} zawory naraz)"
        if items:
            rationale = "; ".join(f"{i['zone']}: {notes[i['zone']]}" for i in items)
        else:
            rationale = "żadna strefa nie wymaga nawadniania"
        skipped = [f"{z}: {n}" for z, n in sorted(notes.items()) if z not in {i["zone"] for i in items}]
        if skipped:
            rationale += " | pominięte: " + "; ".join(skipped)
        return {"items": items, "rationale": rationale[:1000], "notes": notes}
