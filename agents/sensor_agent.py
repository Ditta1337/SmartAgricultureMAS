"""SensorAgent: przekonanie o wilgotności jednej strefy (wariant A, faza 3).

Agent łączy zaszumione odczyty soil_vwc_<zone> z prostym modelem bilansu wody
(ET₀ z czujników pogody, opad, nawadnianie z otwartego zaworu) i co krok publikuje
agro/zone/<zone>/state: wartość, jakość i wiek odczytu.

  * szum: mediana z ostatnich odczytów, potem filtr komplementarny z modelem,
  * brak świeżych odczytów (gubienie, awaria): quality=stale, wartość z modelu,
  * zawieszony czujnik (kilka identycznych odczytów): fault=stuck, wartość z modelu,
  * dryft: w okresie bez wody gleba nie może robić się wilgotniejsza. Jeśli odczyty
    po uwzględnieniu parowania rosną (istotny trend), agent szacuje tempo dryftu
    i odejmuje je od odczytów (source=corrected).

    python agents/sensor_agent.py --zone Z2
"""
import math

from common import PREFIX, Agent, main_for, median

WEATHER = ("weather_air_temp", "weather_wind", "weather_rain", "weather_solar")


class SensorAgent(Agent):
    def __init__(self, zone, cfg, log=print):
        self.zone = zone
        self.z = cfg["zones"][zone]
        self.p = cfg["sensor"]
        super().__init__(f"sensor_{zone}", cfg, log)
        self.subscriptions = [f"{PREFIX}/control", f"{PREFIX}/clock", f"{PREFIX}/sensors/soil_vwc_{zone}",
                              f"{PREFIX}/device/pump/P1/state", f"{PREFIX}/device/valve/+/state"]
        self.subscriptions += [f"{PREFIX}/sensors/{s}" for s in WEATHER]

    def reset(self):
        self.readings = {}        # tick -> surowa wartość
        self.arrivals = []        # surowe wartości w kolejności nadejścia (do wykrycia zawieszenia)
        self.weather = {}         # sensor_id -> {tick: wartość}
        self.valves = {}          # zone -> {tick: open}
        self.pump = {}            # tick -> sprawna i włączona
        self.times = {}           # tick -> sim_time
        self.est = None
        self.last_final = None
        self.stuck = False
        self.drift = False
        self.drift_rate = 0.0     # p.p. na krok
        self.first_tick = None
        self.dry_start = None
        self.dry_loss = {}        # tick -> skumulowane parowanie od początku okresu bez wody [p.p.]
        self.segments = [[]]      # okresy bez wody: [(tick, odczyt + parowanie)]
        self.drift_reported = 0.0
        self.last_quality = None

    @property
    def fault(self):
        # zawieszenie ma pierwszeństwo: zamrożonego odczytu nie da się skorygować o dryft
        return "stuck" if self.stuck else ("drift" if self.drift else None)

    def on_message(self, topic, data):
        parts = topic.split("/")
        tick = data.get("tick")
        if not isinstance(tick, int):
            return
        if parts[1] == "sensors":
            value = data.get("value")
            if not isinstance(value, (int, float)):
                return
            if parts[2] == f"soil_vwc_{self.zone}":
                self.readings[tick] = float(value)
                self.arrivals = (self.arrivals + [float(value)])[-self.p["stuck_samples"]:]
                if self.first_tick is None:
                    self.first_tick = tick
            else:
                self.weather.setdefault(parts[2], {})[tick] = float(value)
        elif parts[1] == "device" and parts[2] == "pump":
            self.pump[tick] = bool(data.get("on")) and not data.get("fault")
        elif parts[1] == "device" and parts[2] == "valve":
            self.valves.setdefault(parts[3], {})[tick] = bool(data.get("open"))

    def on_clock(self):
        self.times[self.tick] = self.sim_time
        # Wiadomości z kroku t przychodzą po agro/clock tego kroku, więc krok t zamykamy
        # dopiero przy zegarze t+1, kiedy znamy już wszystkie jego odczyty.
        start = self.tick - 1 if self.last_final is None else self.last_final + 1
        for t in range(max(start, 0), self.tick):
            self._finalize(t)
            self.last_final = t
        for d in [self.readings, self.pump, self.times, self.dry_loss, *self.weather.values(), *self.valves.values()]:
            for old in [k for k in d if k < self.tick - 300]:
                del d[old]

    # --- model bilansu wody ------------------------------------------------------

    def _wx(self, name, t, default=0.0):
        series = self.weather.get(name, {})
        if t in series:
            return series[t]
        older = [k for k in series if k <= t]
        return series[max(older)] if older else default

    def _step(self, t):
        """Zmiana wilgotności w kroku t [p.p.] i czy strefa dostała wodę."""
        z = self.z
        dt_h = self.minutes / 60
        solar = self._wx("weather_solar", t)
        temp = self._wx("weather_air_temp", t, 20.0)
        wind = self._wx("weather_wind", t)
        rain = self.weather.get("weather_rain", {}).get(t, 0.0)
        e = self.cfg["et0"]
        et0 = max(0.0, e["a"] * solar * dt_h / 1000 * (1 + e["b"] * (temp - 20)) * (1 + e["c"] * wind))
        n_open = sum(1 for v in self.valves.values() if v.get(t))
        irr_mm = 0.0
        if self.valves.get(self.zone, {}).get(t) and self.pump.get(t) and n_open:
            irr_mm = self.cfg["infrastructure"]["pump_flow_m3_h"] * dt_h / n_open / z["area_m2"] * 1000
        eta = 0.9 if z["irrigation"] == "drip" else max(0.3, 0.8 - 0.04 * max(0.0, wind - 3.0))
        loss = z["kc"] * et0 / (10 * z["zr_m"])
        gain = (rain * (1 - z["runoff"]) + eta * irr_mm) / (10 * z["zr_m"])
        return gain - loss, loss, irr_mm > 0 or rain > 0

    def _propagate(self, value, delta):
        z = self.z
        v = value + delta
        if v > z["theta_fc"]:
            v -= z["drain_k"] * (v - z["theta_fc"])
        return min(z["theta_sat"], max(z["theta_wp"], v))

    # --- wykrywanie awarii czujnika ----------------------------------------------

    def _check_stuck(self):
        n = self.p["stuck_samples"]
        stuck = len(self.arrivals) >= n and len(set(self.arrivals)) == 1
        if stuck and not self.stuck:
            self.stuck = True
            self.notify("warning", f"czujnik soil_vwc_{self.zone} zawieszony na {self.arrivals[-1]}, "
                                   f"przechodzę na model bilansu wody", self.zone)
        elif not stuck and self.stuck:
            self.stuck = False
            self.notify("info", f"czujnik soil_vwc_{self.zone} znowu podaje zmienne odczyty", self.zone)

    def _check_drift(self, t):
        """Wspólny trend odczytów ze wszystkich okresów bez wody.

        W okresie bez nawadniania i opadu odczyt + parowanie z modelu powinien być stały.
        Każdy okres ma własny poziom, nachylenie jest wspólne (regresja z efektami stałymi),
        więc z każdym kolejnym okresem oszacowanie dryftu jest dokładniejsze.
        """
        if self.fault == "stuck":
            return
        segs = [seg for seg in self.segments if len(seg) >= 12]
        n = sum(len(seg) for seg in segs)
        if n < self.p["drift_min_ticks"]:
            return
        sxx = sxy = 0.0
        for seg in segs:
            mx = sum(k for k, _ in seg) / len(seg)
            my = sum(v for _, v in seg) / len(seg)
            sxx += sum((k - mx) ** 2 for k, _ in seg)
            sxy += sum((k - mx) * (v - my) for k, v in seg)
        if sxx <= 0:
            return
        slope = sxy / sxx
        sse = 0.0
        for seg in segs:
            mx = sum(k for k, _ in seg) / len(seg)
            my = sum(v for _, v in seg) / len(seg)
            sse += sum((v - my - slope * (k - mx)) ** 2 for k, v in seg)
        dof = n - len(segs) - 1
        t_stat = slope / math.sqrt(sse / dof / sxx) if dof > 0 and sse > 0 else 0.0
        per_day = slope * 24 * 60 / self.minutes
        if self.drift:
            self.drift_rate = slope
            if abs(per_day - self.drift_reported) > 0.5:
                self.drift_reported = per_day
                self.notify("info", f"poprawiam tempo dryftu soil_vwc_{self.zone} na {per_day:+.1f} p.p./dobę "
                                    f"({n} odczytów bez wody)", self.zone)
        elif abs(t_stat) > self.p["drift_t_stat"] and abs(per_day) > self.p["drift_min_pp_day"]:
            self.drift = True
            self.drift_rate, self.drift_reported = slope, per_day
            self.notify("warning", f"czujnik soil_vwc_{self.zone} dryfuje o {per_day:+.1f} p.p./dobę "
                                   f"(t={t_stat:.1f}, {n} odczytów bez nawadniania), koryguję odczyty", self.zone)

    # --- krok ----------------------------------------------------------------------

    def _finalize(self, t):
        if t not in self.times:
            return
        self._check_stuck()
        self._check_drift(t)
        # mediana z ostatnich filter_window_ticks odczytów, które nie są starsze niż max_age_ticks
        recent = sorted(k for k in self.readings if t - self.p["max_age_ticks"] <= k <= t)
        recent = recent[-self.p["filter_window_ticks"]:]
        newest = max(self.readings) if self.readings else None
        age = t - newest if newest is not None else None
        raw = median([self.readings[k] for k in recent]) if recent else None
        pred = self.est

        if self.fault == "stuck":
            quality, source = "faulty", "model"
        elif raw is not None:
            quality = "faulty" if self.drift else "ok"
            source = "corrected" if self.drift else "sensor"
            measured = raw - self.drift_rate * (t - self.first_tick)
            self.est = measured if pred is None else pred + self.p["gain"] * (measured - pred)
        else:
            quality, source = "stale", "model"

        if quality != self.last_quality:
            if quality == "stale" and age is not None:
                self.notify("warning", f"brak świeżych odczytów soil_vwc_{self.zone} (wiek {age} kroków), "
                                       f"używam modelu", self.zone)
            elif quality == "ok" and self.last_quality == "stale":
                self.notify("info", f"odczyty soil_vwc_{self.zone} wróciły", self.zone)
            self.last_quality = quality

        self.publish(f"{PREFIX}/zone/{self.zone}/state", {
            "tick": t, "sim_time": self.times[t], "zone": self.zone,
            "vwc_pct": round(self.est, 2) if self.est is not None else None,
            "quality": quality, "source": source, "fault": self.fault, "age_ticks": age,
            "raw_pct": round(raw, 2) if raw is not None else None})

        delta, loss, wet = self._step(t)
        if self.est is not None:
            self.est = self._propagate(self.est, delta)
        if self.fault != "stuck" and t in self.readings and t in self.dry_loss:
            self.segments[-1].append((t, self.readings[t] + self.dry_loss[t]))
        if wet or self.dry_start is None:
            self.dry_start, self.dry_loss = t + 1, {t + 1: 0.0}
            if self.segments[-1]:
                self.segments.append([])
                while sum(len(seg) for seg in self.segments) > 2000:
                    self.segments.pop(0)
        else:
            self.dry_loss[t + 1] = self.dry_loss.get(t, 0.0) + loss


def main():
    main_for(lambda args, cfg: SensorAgent(args.zone, cfg), "SensorAgent jednej strefy",
             lambda ap: ap.add_argument("--zone", required=True, choices=["Z1", "Z2", "Z3", "Z4"]))


if __name__ == "__main__":
    main()
