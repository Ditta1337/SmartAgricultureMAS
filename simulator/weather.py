"""Pogoda i prognoza opadu.

Cała pogoda jest generowana z góry (na cały przebieg + zapas 48 h na prognozę)
z własnego strumienia losowego. Dzięki temu nie zależy od akcji agentów:
warianty A i B przy tym samym seedzie widzą identyczną pogodę.

Model (krok = minutes_per_tick):
  * temperatura: sinusoida doby (maksimum ok. 15:00) + średnia dnia ~ N + szum AR(1),
  * opad: łańcuch Markowa sucho/mokro co godzinę, ilość ~ Gamma; plus opady
    zaplanowane w konfiguracji (rain_events),
  * wiatr: Weibull co godzinę (osobna średnia dzień/noc), lekko wygładzony,
  * promieniowanie: półsinusoida między wschodem i zachodem × zachmurzenie,
  * wilgotność powietrza: maleje z temperaturą, rośnie przy opadzie.

Prognoza: suma prawdziwego opadu w oknie 6/24/48 h + "fantomowe" opady
(fałszywe prognozy: zapowiedziane, ale nie spadną) + szum rosnący z horyzontem.
"""
import math
import random

HORIZONS_H = [6, 24, 48]


def _day_params(base, overrides, day):
    """Parametry pogody dla dnia `day` (numeracja od 1, jak w scenariuszach)."""
    p = {k: base[k] for k in ("t_mean", "t_amp", "rh_mean", "wind_mean_day", "wind_mean_night")}
    for ov in overrides:
        if ov.get("day_from", 1) <= day <= ov.get("day_to", 10**9):
            for k in p:
                if k in ov:
                    p[k] = ov[k]
            if "t_max" in ov:
                p["t_mean"] = ov["t_max"] - p["t_amp"]
    return p


class Weather:
    def __init__(self, cfg, seed):
        w = cfg["weather"]
        self.minutes_per_tick = cfg["minutes_per_tick"]
        self.tph = 60 // self.minutes_per_tick
        self.tpd = 24 * self.tph
        self.n_ticks = cfg["days"] * self.tpd + max(HORIZONS_H) * self.tph
        rng = random.Random(f"{seed}:weather")

        self.air_temp, self.rh, self.wind, self.rain, self.solar = [], [], [], [], []
        markov = w.get("rain_markov", {})
        k = w.get("wind_weibull_k", 2.0)
        wet = False
        wind_h = w["wind_mean_night"]
        ar = 0.0
        n_days = self.n_ticks // self.tpd + 1
        hour_rain = []
        hour_wind = []
        day_params, day_cloud = [], []
        for d in range(n_days):
            p = _day_params(w, w.get("overrides", []), d + 1)
            p["t_mean"] += rng.gauss(0, w.get("t_day_sd", 0.0))
            day_params.append(p)
            day_cloud.append(rng.betavariate(2, 5))
            for h in range(24):
                u_wet, g = rng.random(), rng.gammavariate(markov.get("gamma_shape", 0.8), 1.0)
                p_wet = markov.get("p_wet_to_wet", 0.6) if wet else markov.get("p_dry_to_wet", 0.01)
                wet = markov.get("enabled", True) and u_wet < p_wet
                hour_rain.append(g * markov.get("gamma_scale_mm", 1.5) if wet else 0.0)
                is_day = w["sunrise_h"] <= h < w["sunset_h"]
                mean = p["wind_mean_day"] if is_day else p["wind_mean_night"]
                wb = rng.weibullvariate(mean / math.gamma(1 + 1 / k), k)
                wind_h = 0.5 * wind_h + 0.5 * wb
                hour_wind.append(min(wind_h, 30.0))

        scheduled = [0.0] * self.n_ticks
        for ev in w.get("rain_events", []):
            self._spread(scheduled, ev)

        for t in range(self.n_ticks):
            d, hour = divmod(t, self.tpd)
            h_idx = t // self.tph
            hour_f = hour / self.tph
            p = day_params[d]
            ar = 0.9 * ar + rng.gauss(0, 0.2)
            rain = hour_rain[h_idx] / self.tph + scheduled[t]
            temp = p["t_mean"] + p["t_amp"] * math.sin(2 * math.pi * (hour_f - 9) / 24) + ar
            if rain > 0:
                temp -= 2.0
            cloud = max(day_cloud[d], 0.85) if rain > 0 else day_cloud[d]
            day_len = w["sunset_h"] - w["sunrise_h"]
            x = (hour_f - w["sunrise_h"]) / day_len
            solar = w["solar_max"] * math.sin(math.pi * x) * (1 - 0.75 * cloud) if 0 < x < 1 else 0.0
            rh = p["rh_mean"] - 2.5 * (temp - p["t_mean"]) + (25.0 if rain > 0 else 0.0)
            self.air_temp.append(temp)
            self.rh.append(min(100.0, max(15.0, rh)))
            self.wind.append(hour_wind[h_idx])
            self.rain.append(rain)
            self.solar.append(max(0.0, solar))

        self._init_forecast(cfg, seed)

    def _spread(self, arr, ev):
        """Rozkłada zdarzenie {day, hour, mm, duration_h} równo na kroki."""
        start = (ev["day"] - 1) * self.tpd + int(ev["hour"] * self.tph)
        n = max(1, int(ev.get("duration_h", 2) * self.tph))
        for t in range(start, min(start + n, len(arr))):
            arr[t] += ev["mm"] / n

    def at(self, tick):
        return {
            "air_temp_c": self.air_temp[tick],
            "rh_pct": self.rh[tick],
            "wind_m_s": self.wind[tick],
            "rain_mm": self.rain[tick],
            "solar_w_m2": self.solar[tick],
        }

    # --- prognoza ---------------------------------------------------------

    def _init_forecast(self, cfg, seed):
        fc = cfg.get("forecast", {})
        ff = cfg.get("disturbances", {}).get("false_forecast", {})
        self.fc_rng = random.Random(f"{seed}:forecast")
        self.phantom = [0.0] * self.n_ticks
        self.phantom_events = []
        prob = ff.get("prob_24h", 0.0) if ff.get("enabled", False) else 0.0
        for d in range(cfg["days"] + 2):
            u, hour, mm = self.fc_rng.random(), self.fc_rng.uniform(6, 20), self.fc_rng.uniform(8, 15)
            if u < prob:
                self.phantom_events.append({"day": d + 1, "hour": round(hour, 2), "mm": round(mm, 1),
                                            "duration_h": 3, "source": "random"})
        for ev in fc.get("phantom_events", []):
            self.phantom_events.append({**ev, "source": "config"})
        for ev in self.phantom_events:
            self._spread(self.phantom, ev)
        self.fc_noise = fc.get("noise_sd", 0.1)

    def add_phantom(self, start_tick, mm, n_ticks, source="live"):
        """Fałszywy opad dodany w trakcie przebiegu: prognoza go pokaże, deszcz nie spadnie."""
        for t in range(start_tick, min(start_tick + n_ticks, self.n_ticks)):
            self.phantom[t] += mm / n_ticks
        ev = {"start_tick": start_tick, "mm": mm, "duration_ticks": n_ticks, "source": source}
        self.phantom_events.append(ev)
        return ev

    def forecast(self, tick):
        """Zwraca (wiadomość prognozy, prawda do logu)."""
        rain_mm, rain_prob, truth = [], [], []
        for i, h in enumerate(HORIZONS_H):
            lo, hi = tick + 1, min(self.n_ticks, tick + 1 + h * self.tph)
            true_sum = sum(self.rain[lo:hi])
            phantom_sum = sum(self.phantom[lo:hi])
            z_mm, z_p = self.fc_rng.gauss(0, 1), self.fc_rng.gauss(0, 1)
            base = true_sum + phantom_sum
            mm = base * math.exp(z_mm * self.fc_noise * (1 + h / 24))
            if base >= 0.5:
                p = 0.85 - 0.1 * i + 0.05 * z_p
                p = min(0.95, max(0.3, p))
            else:
                mm = 0.0
                p = min(0.3, max(0.0, 0.05 + 0.05 * i + 0.03 * z_p))
            rain_mm.append(round(mm, 1))
            rain_prob.append(round(p, 2))
            truth.append({"horizon_h": h, "true_mm": round(true_sum, 2), "phantom_mm": round(phantom_sum, 2)})
        text = "Prognoza opadu: " + "; ".join(
            f"{h} h: {mm} mm (p={p})" for h, mm, p in zip(HORIZONS_H, rain_mm, rain_prob))
        return {"horizon_h": list(HORIZONS_H), "rain_mm": rain_mm, "rain_prob": rain_prob,
                "text": text[:300]}, truth
