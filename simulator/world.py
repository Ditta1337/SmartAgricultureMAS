"""Model świata: 4 strefy pola, pompa P1 ze zbiornikiem, zawory, czujniki, zakłócenia.

Ten moduł nie wie nic o MQTT: runner (sim.py) podaje mu komendy i wstrzyknięcia,
a odbiera wiadomości do publikacji i rekordy prawdziwego stanu do logu.
Dzięki temu model można testować i uruchamiać bez brokera.

Bilans wody strefy (uproszczony "model wiadra", krok 15 min):

    θ ← θ + (P·(1 − r) + η·I − Kc·ET₀) / (10·Zr)        [p.p. obj.]
    jeśli θ > θ_FC:  θ ← θ − k_d·(θ − θ_FC)             (odpływ nadmiaru)
    θ ∈ [θ_WP, θ_SAT]

    ET₀ = a · Rs·Δt/1000 · (1 + b·(T − 20)) · (1 + c·u)  [mm/krok]

  P – opad [mm], r – udział spływu (stok), I – dawka [mm] = objętość / pow. strefy,
  η – sprawność (kroplowe 0,9; zraszanie 0,8 − 0,04·max(0, u − 3)),
  Kc – współczynnik uprawy, Zr – głębokość korzeni [m] (1 mm wody = 0,1/Zr p.p.),
  Rs – promieniowanie [W/m²], T – temp. powietrza [°C], u – wiatr [m/s].
"""
import fnmatch
import json
import math
import random
from datetime import datetime, timedelta

from weather import Weather

# sensor_id (wzorzec) -> (unit, min, max, bazowe σ szumu)
SENSOR_SPECS = {
    "soil_vwc": ("pct", 0.0, 60.0, None),  # σ z disturbances.sensor_noise.vwc_sigma
    "soil_temp": ("C", -10.0, 50.0, 0.3),
    "weather_air_temp": ("C", -20.0, 50.0, 0.5),
    "weather_rh": ("pct", 0.0, 100.0, 2.0),
    "weather_wind": ("m_s", 0.0, 30.0, 0.5),
    "weather_rain": ("mm", 0.0, 1000.0, 0.0),
    "weather_solar": ("W_m2", 0.0, 1200.0, 20.0),
}
WEATHER_SENSORS = ["weather_air_temp", "weather_rh", "weather_wind", "weather_rain", "weather_solar"]

FAULT_TYPES = {
    "pump_offline": "pump",
    "valve_offline": "valve",
    "sensor_stuck": "sensor",
    "sensor_offline": "sensor",
}
MAX_REASON_LEN = 300
MAX_ID_LEN = 64
MIN_DURATION, MAX_DURATION = 1, 120
ENVELOPE = ("value", "agent_id", "tick", "reason", "cmd_id")


def _short(v, limit=40):
    """Wartość do komunikatu o odrzuceniu: JSON, ucięty, żeby powód był krótki."""
    try:
        s = json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_integral_number(v):
    if _is_int(v):
        return True
    return isinstance(v, float) and math.isfinite(v) and v.is_integer()


class World:
    def __init__(self, cfg):
        self.cfg = cfg
        self.seed = cfg["seed"]
        self.scenario = cfg.get("scenario", "custom")
        self.minutes = cfg["minutes_per_tick"]
        self.tph = 60 // self.minutes
        self.tpd = 24 * self.tph
        self.n_ticks = cfg["days"] * self.tpd
        self.start_time = datetime.fromisoformat(cfg["start_time"])
        self.tick = 0
        self.weather = Weather(cfg, self.seed)
        self.rng_sensors = random.Random(f"{self.seed}:sensors")
        self.rng_devices = random.Random(f"{self.seed}:devices")
        self.rng_telemetry = random.Random(f"{self.seed}:telemetry")
        self.pending_telemetry = {}  # tick publikacji -> [(temat, msg, qos)]
        self.dist = json.loads(json.dumps(cfg.get("disturbances", {})))

        f = cfg["field"]
        self.zones = {}
        for zid, z in f["zones"].items():
            self.zones[zid] = {
                **z,
                "theta": float(z["theta_init"]),
                "soil_temp": float(cfg["weather"]["t_mean"] - 3.0),
                "valve_open": False,
                "valve_remaining_min": 0.0,
                "valve_fault": None,
                "blocked": False,
            }
        self.pump = {"on": False, "fault": None, "flow_m3_h": f["pump"]["flow_m3_h"]}
        t = f["tank"]
        self.tank = {"capacity_m3": t["capacity_m3"], "m3": t["capacity_m3"] * t["init_pct"] / 100,
                     "inflow_m3_h": t["inflow_m3_h"], "min_pct_for_pump": t.get("min_pct_for_pump", 5.0)}
        self.limit_today = f.get("daily_limit_m3")
        self.used_today = 0.0
        self.used_total = 0.0
        self.et = cfg["et0"]

        self.sensor_ids = []
        for zid in self.zones:
            self.sensor_ids += [f"soil_vwc_{zid}", f"soil_temp_{zid}"]
        self.sensor_ids += WEATHER_SENSORS
        self.actuator_ids = ["pump_P1"] + [f"valve_{z}" for z in self.zones]

        self.faults = []            # aktywne awarie
        self.fault_seq = 0
        self.scheduled = sorted(
            (self._normalize_fault(dict(f), "config") for f in cfg.get("faults", [])),
            key=lambda x: x["at_tick"])
        self.events = sorted((self._normalize_event(e) for e in cfg.get("events", [])),
                             key=lambda x: (x[0], x[1]))
        self.active_events = []
        self.pending_readings = {}  # tick publikacji -> [(sensor_id, msg)]
        self.last_measured = {}
        self.seen_cmd_ids = set()
        self.max_cmd_age = cfg.get("validation", {}).get("max_cmd_age_ticks", 4)
        self.fc_every = cfg.get("forecast", {}).get("every_ticks", self.tph)
        self.last_flux = {}

    # --- czas -------------------------------------------------------------

    def sim_time(self, tick=None):
        t = self.tick if tick is None else tick
        return (self.start_time + timedelta(minutes=self.minutes * t)).isoformat()

    def _tick_of(self, spec):
        if "at_tick" in spec:
            return int(spec["at_tick"])
        if "day" in spec:
            return (int(spec["day"]) - 1) * self.tpd + int(float(spec.get("hour", 0)) * self.tph)
        if "at" in spec:
            dt = datetime.fromisoformat(spec["at"]) - self.start_time
            return int(dt.total_seconds() // 60 // self.minutes)
        return None

    # --- awarie i zakłócenia ------------------------------------------------

    def _normalize_fault(self, spec, source):
        ftype = spec.get("type")
        if ftype not in FAULT_TYPES:
            raise ValueError(f"nieznany typ awarii: {ftype!r}; dozwolone: {sorted(FAULT_TYPES)}")
        kind = FAULT_TYPES[ftype]
        target = spec.get("target", "pump_P1" if kind == "pump" else None)
        valid = {"pump": ["pump_P1"], "valve": self.actuator_ids[1:], "sensor": self.sensor_ids}[kind]
        if target not in valid:
            raise ValueError(f"zły cel awarii {ftype}: {target!r}; dozwolone: {valid}")
        at = self._tick_of(spec)
        dur = spec.get("duration_ticks")
        if dur is None and spec.get("duration_h") is not None:
            dur = int(round(float(spec["duration_h"]) * self.tph))
        if dur is not None and (not _is_integral_number(dur) or dur < 1):
            raise ValueError(f"duration_ticks musi być liczbą całkowitą ≥ 1, jest {dur!r}")
        return {"type": ftype, "target": target, "at_tick": at if at is not None else self.tick,
                "duration_ticks": int(dur) if dur is not None else None, "source": source}

    def _normalize_event(self, e):
        tick = self._tick_of(e)
        if tick is None:
            raise ValueError(f"zdarzenie {e.get('event_id')} bez at_tick/day/at")
        return (tick, e.get("event_id", ""), e)

    def _start_fault(self, f):
        self.fault_seq += 1
        fault = {"fault_id": f"F{self.fault_seq}", **f, "start_tick": self.tick,
                 "end_tick": self.tick + f["duration_ticks"] if f["duration_ticks"] else None}
        tgt = f["target"]
        if f["type"] == "pump_offline":
            self.pump["on"] = False
            self.pump["fault"] = "offline"
        elif f["type"] == "valve_offline":
            z = self.zones[tgt[len("valve_"):]]
            z["valve_open"], z["valve_remaining_min"], z["valve_fault"] = False, 0.0, "offline"
        elif f["type"] == "sensor_stuck":
            fault["stuck_value"] = self.last_measured.get(tgt)
        self.faults = [x for x in self.faults if not (x["type"] == f["type"] and x["target"] == tgt)]
        self.faults.append(fault)
        return {"type": "fault", "tick": self.tick, "sim_time": self.sim_time(), "action": "start", "fault": fault}

    def _end_fault(self, fault, why):
        self.faults.remove(fault)
        tgt = fault["target"]
        if fault["type"] == "pump_offline":
            self.pump["fault"] = None
        elif fault["type"] == "valve_offline":
            self.zones[tgt[len("valve_"):]]["valve_fault"] = None
        return {"type": "fault", "tick": self.tick, "sim_time": self.sim_time(), "action": "end",
                "why": why, "fault": fault}

    def inject(self, spec, source="live"):
        """Wstrzyknięcie na żywo. Zwraca (ok, powód, rekordy do logu)."""
        if not isinstance(spec, dict):
            return False, "spec_not_object", []
        t = spec.get("type")
        if t == "clear":
            target = spec.get("target")
            hit = [f for f in self.faults if target in (None, "all", f["target"], f["fault_id"])]
            if not hit:
                return False, "no_matching_fault", []
            return True, None, [self._end_fault(f, f"cleared:{source}") for f in hit]
        if t == "phantom_forecast":
            return self._inject_phantom(spec, source)
        if t == "set_disturbance":
            name, params = spec.get("name"), spec.get("params")
            if name == "false_forecast":
                return False, "false_forecast_only_at_start (na żywo: type=phantom_forecast)", []
            if name not in self.dist or not isinstance(params, dict):
                return False, f"unknown_disturbance (dozwolone: {sorted(self.dist)})", []
            unknown = set(params) - set(self.dist[name])
            if unknown:
                return False, f"unknown_params: {sorted(unknown)}", []
            self.dist[name].update(params)
            return True, None, [{"type": "disturbance_set", "tick": self.tick, "sim_time": self.sim_time(),
                                 "name": name, "params": params, "now": self.dist[name], "source": source}]
        try:
            f = self._normalize_fault({**spec, "at_tick": self.tick}, source)
        except (ValueError, TypeError) as e:
            return False, str(e), []
        return True, None, [self._start_fault(f)]

    def _inject_phantom(self, spec, source):
        params = {"in_h": spec.get("in_h", 6), "mm": spec.get("mm", 12), "duration_h": spec.get("duration_h", 3)}
        limits = {"in_h": (0, 48), "mm": (0.1, 100), "duration_h": (0.25, 24)}
        for key, (lo, hi) in limits.items():
            v = params[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                return False, f"out_of_range:{key}={_short(v)} ({lo}..{hi})", []
        start = self.tick + 1 + int(round(params["in_h"] * self.tph))
        n = max(1, int(round(params["duration_h"] * self.tph)))
        ev = self.weather.add_phantom(start, float(params["mm"]), n, source)
        return True, None, [{"type": "phantom_forecast", "tick": self.tick, "sim_time": self.sim_time(),
                             "event": ev, "source": source}]

    def begin_tick(self):
        """Początek kroku: reset licznika dobowego, koniec/start awarii, zdarzenia operatora."""
        recs = []
        if self.tick > 0 and self.tick % self.tpd == 0:
            recs.append({"type": "day_reset", "tick": self.tick, "sim_time": self.sim_time(),
                         "used_yesterday_m3": round(self.used_today, 3)})
            self.used_today = 0.0
        for f in [f for f in self.faults if f["end_tick"] is not None and f["end_tick"] <= self.tick]:
            recs.append(self._end_fault(f, "duration_elapsed"))
        while self.scheduled and self.scheduled[0]["at_tick"] <= self.tick:
            recs.append(self._start_fault(self.scheduled.pop(0)))
        return recs

    def _fault_on(self, ftype, target):
        return next((f for f in self.faults if f["type"] == ftype and f["target"] == target), None)

    # --- komendy aktuatorów -------------------------------------------------

    def handle_command(self, actuator_id, raw):
        """Waliduje i wykonuje komendę. raw: bytes/str (surowy payload MQTT) albo obiekt.
        Zwraca (ack do publikacji, rekord do logu)."""
        payload, reason = None, None
        if isinstance(raw, (bytes, bytearray, str)):
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as e:
                reason = f"invalid_json:{e.msg} (pos {e.pos})"
            except (ValueError, UnicodeDecodeError):
                reason = "invalid_json:not UTF-8"
        else:
            payload = raw
        if reason is None:
            reason = self._validate_and_apply(actuator_id, payload)
        cmd_id = payload.get("cmd_id") if isinstance(payload, dict) else None
        if not isinstance(cmd_id, str):
            cmd_id = None
        ack = {"cmd_id": cmd_id, "tick": self.tick, "sim_time": self.sim_time(),
               "accepted": reason is None, "reason": reason}
        if reason is None and isinstance(payload, dict):
            self.seen_cmd_ids.add(cmd_id)
        rec = {"type": "command", "tick": self.tick, "sim_time": self.sim_time(), "actuator": actuator_id,
               "agent_id": payload.get("agent_id") if isinstance(payload, dict) else None,
               "cmd_id": cmd_id, "accepted": ack["accepted"], "reason": reason,
               "payload": payload if payload is not None else
               (raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw)}
        return ack, rec

    def _check_format(self, actuator_id, p):
        """Format, urządzenie i zakres wartości (bez stanu świata). Zwraca powód albo None."""
        if not isinstance(p, dict):
            return f"invalid_type:payload={_short(p)} (expected object)"
        for key in ENVELOPE:
            if key not in p:
                return f"missing_field:{key}"
        unknown = sorted(set(p) - set(ENVELOPE))
        if unknown:
            return f"unexpected_field:{unknown[0]}"
        for key in ("agent_id", "cmd_id", "reason"):
            if not isinstance(p[key], str):
                return f"invalid_type:{key}={_short(p[key])} (expected string)"
            if not p[key].strip():
                return f"empty_field:{key}"
        for key, limit in (("agent_id", MAX_ID_LEN), ("cmd_id", MAX_ID_LEN), ("reason", MAX_REASON_LEN)):
            if len(p[key]) > limit:
                return f"too_long:{key} (len {len(p[key])}, max {limit})"
        if not _is_int(p["tick"]):
            return f"invalid_type:tick={_short(p['tick'])} (expected integer)"

        value = p["value"]
        if actuator_id == "pump_P1":
            if not isinstance(value, bool):
                return f"invalid_type:value={_short(value)} (expected true|false)"
            return None
        if not actuator_id.startswith("valve_"):
            return f"unknown_actuator:{actuator_id} (known: {', '.join(self.actuator_ids)})"
        zid = actuator_id[len("valve_"):]
        if zid not in self.zones:
            return f"unknown_zone:{zid} (known: {', '.join(self.zones)})"
        if not isinstance(value, dict):
            return f"invalid_type:value={_short(value)} (expected object)"
        if "action" not in value:
            return "missing_field:value.action"
        action = value["action"]
        if action not in ("open", "close"):
            return f"unknown_action:value.action={_short(action)} (expected open|close)"
        allowed = {"action", "duration_min"} if action == "open" else {"action"}
        extra = sorted(set(value) - allowed)
        if extra:
            return f"unexpected_field:value.{extra[0]}"
        if action == "open":
            if "duration_min" not in value:
                return "missing_field:value.duration_min"
            dur = value["duration_min"]
            if not _is_integral_number(dur):
                return f"invalid_type:value.duration_min={_short(dur)} (expected integer)"
            if not MIN_DURATION <= dur <= MAX_DURATION:
                return f"out_of_range:value.duration_min={_short(dur)} ({MIN_DURATION}..{MAX_DURATION})"
        return None

    def _validate_and_apply(self, actuator_id, p):
        # Kolejność: format i zakres -> świeżość komendy -> stan urządzeń. Dzięki temu błędna
        # komenda nigdy nie dostaje powodu opisującego stan świata.
        reason = self._check_format(actuator_id, p)
        if reason:
            return reason
        if p["tick"] > self.tick:
            return f"tick_in_future:tick={p['tick']} (now {self.tick})"
        if p["tick"] < self.tick - self.max_cmd_age:
            return f"stale_command:tick={p['tick']} (now {self.tick}, max age {self.max_cmd_age})"
        if p["cmd_id"] in self.seen_cmd_ids:
            return f"duplicate_cmd_id:{_short(p['cmd_id'])}"

        # Powody stanu (device_fault, pump_off, tank_low, daily_limit_reached, device_error)
        # zostają bez dopisków: agenci porównują je wprost.
        value = p["value"]
        if actuator_id == "pump_P1":
            if self.pump["fault"]:
                return "device_fault"
            if value and self.tank_pct() < self.tank["min_pct_for_pump"]:
                return "tank_low"
            if value and self.limit_today is not None and self.water_left() <= 0:
                return "daily_limit_reached"
            self.pump["on"] = value
            return None

        z = self.zones[actuator_id[len("valve_"):]]
        if z["valve_fault"]:
            return "device_fault"
        if value["action"] == "close":
            z["valve_open"], z["valve_remaining_min"] = False, 0.0
            return None
        if not self.pump["on"]:
            return "pump_off"
        vf = self.dist.get("valve_cmd_failure", {})
        u = self.rng_devices.random()
        if vf.get("enabled") and u < vf.get("prob", 0.0):
            return "device_error"
        z["valve_open"], z["valve_remaining_min"] = True, float(value["duration_min"])
        return None

    # --- woda -------------------------------------------------------------

    def tank_pct(self):
        return 100.0 * self.tank["m3"] / self.tank["capacity_m3"]

    def water_left(self):
        if self.limit_today is None:
            return None
        return max(0.0, self.limit_today - self.used_today)

    # --- fizyka -----------------------------------------------------------

    def et0(self, wx):
        e = self.et
        dt_h = self.minutes / 60
        val = (e["a"] * wx["solar_w_m2"] * dt_h / 1000
               * (1 + e["b"] * (wx["air_temp_c"] - 20)) * (1 + e["c"] * wx["wind_m_s"]))
        return max(0.0, val)

    def efficiency(self, zone, wind):
        if zone["irrigation"] == "drip":
            return 0.9
        return max(0.3, 0.8 - 0.04 * max(0.0, wind - 3.0))

    def step(self):
        """Przesuwa świat o jeden krok [tick, tick+1)."""
        wx = self.weather.at(self.tick)
        dt_h = self.minutes / 60
        et0 = self.et0(wx)

        open_z = [zid for zid, z in self.zones.items() if z["valve_open"]]
        flowing = self.pump["on"] and not self.pump["fault"] and open_z
        demand = {}
        if flowing:
            per_valve = self.pump["flow_m3_h"] * dt_h / len(open_z)
            for zid in open_z:
                frac = min(self.zones[zid]["valve_remaining_min"], self.minutes) / self.minutes
                demand[zid] = per_valve * frac
        total = sum(demand.values())
        avail = self.tank["m3"] + self.tank["inflow_m3_h"] * dt_h
        if self.limit_today is not None:
            avail = min(avail, self.water_left())
        scale = min(1.0, avail / total) if total > 0 else 0.0
        used = total * scale
        self.tank["m3"] = min(self.tank["capacity_m3"],
                              self.tank["m3"] + self.tank["inflow_m3_h"] * dt_h - used)
        self.used_today += used
        self.used_total += used

        flux = {}
        for zid, z in self.zones.items():
            vol = demand.get(zid, 0.0) * scale
            irr_mm = vol / z["area_m2"] * 1000
            eta = self.efficiency(z, wx["wind_m_s"])
            p_eff = wx["rain_mm"] * (1 - z["runoff"])
            etc = z["kc"] * et0
            theta = z["theta"] + (p_eff + eta * irr_mm - etc) / (10 * z["zr_m"])
            drain_pp = z["drain_k"] * (theta - z["theta_fc"]) if theta > z["theta_fc"] else 0.0
            theta = min(z["theta_sat"], max(z["theta_wp"], theta - drain_pp))
            z["theta"] = theta
            z["soil_temp"] += 0.05 * (wx["air_temp_c"] - z["soil_temp"])
            if z["valve_open"]:
                z["valve_remaining_min"] -= self.minutes
                if z["valve_remaining_min"] <= 0:
                    z["valve_open"], z["valve_remaining_min"] = False, 0.0
            flux[zid] = {"water_m3": round(vol, 4), "irr_mm": round(irr_mm, 4), "eta": round(eta, 3),
                         "rain_eff_mm": round(p_eff, 4), "etc_mm": round(etc, 4),
                         "drain_mm": round(drain_pp * 10 * z["zr_m"], 4)}
        self.last_flux = {"tick": self.tick, "et0_mm": round(et0, 4), "pumped_m3": round(used, 4),
                          "zones": flux}
        self.tick += 1
        return self.last_flux

    # --- czujniki i wiadomości ----------------------------------------------

    def _true_sensor_values(self):
        wx = self.weather.at(self.tick)
        vals = {}
        for zid, z in self.zones.items():
            vals[f"soil_vwc_{zid}"] = z["theta"]
            vals[f"soil_temp_{zid}"] = z["soil_temp"]
        vals["weather_air_temp"] = wx["air_temp_c"]
        vals["weather_rh"] = wx["rh_pct"]
        vals["weather_wind"] = wx["wind_m_s"]
        vals["weather_rain"] = self.weather.rain[self.tick - 1] if self.tick > 0 else 0.0
        vals["weather_solar"] = wx["solar_w_m2"]
        return vals

    @staticmethod
    def _spec(sid):
        for prefix, spec in SENSOR_SPECS.items():
            if sid.startswith(prefix):
                return spec
        raise KeyError(sid)

    def _matches(self, sid, patterns):
        return any(fnmatch.fnmatch(sid, p) for p in patterns)

    def sensor_readings(self):
        """Odczyty do publikacji w tym kroku + rekord prawdy (true vs measured vs status)."""
        d = self.dist
        noise, drop = d.get("sensor_noise", {}), d.get("dropout", {})
        delay, drift = d.get("delay", {}), d.get("drift", {})
        truth = {}
        now = self.sim_time()
        for sid, true_val in self._true_sensor_values().items():
            # Stała liczba losowań na czujnik i krok: włączenie jednego zakłócenia
            # nie przesuwa strumienia losowego pozostałych.
            g, u_drop, u_delay = self.rng_sensors.gauss(0, 1), self.rng_sensors.random(), self.rng_sensors.random()
            unit, lo, hi, sigma = self._spec(sid)
            if sigma is None:
                sigma = noise.get("vwc_sigma", 0.0)
            else:
                sigma *= noise.get("scale", 1.0)
            measured = true_val + (g * sigma if noise.get("enabled") else 0.0)
            if drift.get("enabled") and sid in drift.get("sensors", []) and self.tick >= drift.get("from_tick", 0):
                measured += drift.get("pp_per_h", 0.0) * (self.tick - drift.get("from_tick", 0)) / self.tph
            measured = round(min(hi, max(lo, measured)), 2)
            status = "ok"
            stuck = self._fault_on("sensor_stuck", sid)
            if stuck:
                if stuck.get("stuck_value") is None:
                    stuck["stuck_value"] = measured
                measured, status = stuck["stuck_value"], "stuck"
            self.last_measured[sid] = measured
            entry = {"true": round(true_val, 4), "measured": measured}
            if self._fault_on("sensor_offline", sid):
                entry["status"] = "offline"
            elif drop.get("enabled") and self._matches(sid, drop.get("sensors", ["*"])) and u_drop < drop.get("prob", 0):
                entry["status"] = "dropped"
            else:
                lag = 0
                if delay.get("enabled") and self._matches(sid, delay.get("sensors", ["*"])):
                    lag = int(u_delay * (delay.get("max_ticks", 0) + 1))
                msg = {"tick": self.tick, "sim_time": now, "value": measured, "unit": unit}
                self.pending_readings.setdefault(self.tick + lag, []).append((sid, msg))
                entry["status"] = status if lag == 0 else f"{status}+delay{lag}"
            truth[sid] = entry
        due = self.pending_readings.pop(self.tick, [])
        return due, truth

    def observe(self):
        """Wiadomości do publikacji w bieżącym kroku i rekordy do logu prawdy.
        Zwraca (lista (temat_względny, payload, qos), lista rekordów)."""
        now, t = self.sim_time(), self.tick
        out = [("clock", {"tick": t, "sim_time": now, "scenario": self.scenario, "seed": self.seed}, 0)]
        recs = []
        due, sensors_truth = self.sensor_readings()
        out += [(f"sensors/{sid}", msg, 0) for sid, msg in due]
        if t % self.fc_every == 0:
            fc, fc_truth = self.weather.forecast(t)
            out.append(("forecast", {"tick": t, "sim_time": now, **fc}, 0))
            recs.append({"type": "forecast", "tick": t, "sim_time": now, "published": fc, "truth": fc_truth})
        left = self.water_left()
        telemetry = [("resource/water", {
            "tick": t, "sim_time": now, "tank_pct": round(self.tank_pct(), 2),
            "used_today_m3": round(self.used_today, 3), "limit_today_m3": self.limit_today,
            "water_left_today_m3": round(left, 3) if left is not None else None}, 0)]
        telemetry.append(("device/pump/P1/state", {"tick": t, "sim_time": now, "on": self.pump["on"],
                                                   "fault": self.pump["fault"]}, 0))
        for zid, z in self.zones.items():
            telemetry.append((f"device/valve/{zid}/state", {"tick": t, "sim_time": now, "zone": zid,
                                                            "open": z["valve_open"], "fault": z["valve_fault"]}, 0))
        due, telemetry_lag = self._route_telemetry(telemetry)
        out += due
        while self.events and self.events[0][0] <= t:
            _, _, e = self.events.pop(0)
            msg = {"tick": t, "sim_time": now, "event_id": e.get("event_id", ""), "zone": e.get("zone"),
                   "from": e["from"], "to": e["to"], "no_irrigation": bool(e.get("no_irrigation", False)),
                   "note": str(e.get("note", ""))[:300]}
            out.append(("event", msg, 1))
            self.active_events.append(msg)
            recs.append({"type": "operator_event", "tick": t, "sim_time": now, "event": msg})
        for z in self.zones.values():
            z["blocked"] = False
        for e in self.active_events:
            if e["no_irrigation"] and e["from"] <= now < e["to"]:
                for zid in ([e["zone"]] if e["zone"] else self.zones):
                    if zid in self.zones:
                        self.zones[zid]["blocked"] = True
        recs.append(self.truth_state(sensors_truth, telemetry_lag))
        return out, recs

    def _route_telemetry(self, msgs):
        """Zakłócenie device_delay: stan urządzeń i zbiornika dochodzi 0…max_ticks kroków później
        (z oryginalnym tick). Zwraca (wiadomości do publikacji teraz, opóźnienia do logu prawdy)."""
        dd = self.dist.get("device_delay", {})
        lags = {}
        for topic, msg, qos in msgs:
            u = self.rng_telemetry.random()  # stała liczba losowań na krok
            lag = int(u * (dd.get("max_ticks", 0) + 1)) if dd.get("enabled") else 0
            lags[topic] = lag
            self.pending_telemetry.setdefault(self.tick + lag, []).append((topic, msg, qos))
        return self.pending_telemetry.pop(self.tick, []), lags

    def truth_state(self, sensors_truth, telemetry_lag=None):
        wx = self.weather.at(self.tick)
        return {
            "type": "state", "tick": self.tick, "sim_time": self.sim_time(),
            "zones": {zid: {"theta": round(z["theta"], 4), "soil_temp": round(z["soil_temp"], 3),
                            "valve_open": z["valve_open"], "valve_remaining_min": z["valve_remaining_min"],
                            "valve_fault": z["valve_fault"], "blocked": z["blocked"],
                            "theta_stress": z["theta_stress"], "theta_fc": z["theta_fc"]}
                      for zid, z in self.zones.items()},
            "weather": {k: round(v, 3) for k, v in wx.items()},
            "pump": {"on": self.pump["on"], "fault": self.pump["fault"]},
            "water": {"tank_m3": round(self.tank["m3"], 3), "tank_pct": round(self.tank_pct(), 2),
                      "used_today_m3": round(self.used_today, 3), "used_total_m3": round(self.used_total, 3),
                      "limit_today_m3": self.limit_today},
            "last_step": self.last_flux,
            "active_faults": [{"fault_id": f["fault_id"], "type": f["type"], "target": f["target"]}
                              for f in self.faults],
            "disturbances": {k: v.get("enabled", False) for k, v in self.dist.items()},
            "sensors": sensors_truth,
            "telemetry_lag": telemetry_lag or {},
        }
