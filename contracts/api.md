# Kontrakt API: symulator ↔ agenci — Smart Agriculture MAS

To jest umowa między symulatorem a agentami. Oba warianty MAS (klasyczny **A** i z LLM **B**)
korzystają z **tego samego** kontraktu. Zmiana kontraktu po fazie 1 wymaga
krótkiego uzasadnienia w `CHANGELOG.md`.

Prefiks: `agro/` · czas: `sim_time` (ISO-8601) · krok: 15 min = 1 `tick` · strefy: `Z1`…`Z4`  
Wersja: **1** · tag: `faza-1`

## Tematy MQTT

| Temat | Kierunek | Kto publikuje | Treść (JSON) | QoS |
| --- | --- | --- | --- | --- |
| `agro/clock` | sym → agenci | symulator | `{"tick": int, "sim_time": ISO-8601, "scenario": str, "seed": int}` | 0 |
| `agro/control` | sym → agenci | symulator | `{"event": "start"\|"stop", "run_id": str}` | 1 |
| `agro/sensors/<sensor_id>` | sym → agenci | symulator | `{"tick": int, "sim_time": str, "value": number, "unit": "pct"\|"C"\|"m_s"\|"mm"\|"W_m2"}` | 0 |
| `agro/forecast` | sym → Planner | symulator | `{"tick": int, "sim_time": str, "horizon_h": [6,24,48], "rain_mm": number[3], "rain_prob": number[3], "text": str≤300}` | 0 |
| `agro/resource/water` | sym → ResourceAgent | symulator | `{"tick": int, "sim_time": str, "tank_pct": 0…100, "used_today_m3": number, "limit_today_m3": number\|null, "water_left_today_m3": number\|null}` | 0 |
| `agro/device/pump/P1/state` | sym → ResourceAgent | symulator | `{"tick": int, "sim_time": str, "on": bool, "fault": null\|"offline"}` | 0 |
| `agro/device/valve/<zone>/state` | sym → ValveAgent | symulator | `{"tick": int, "sim_time": str, "zone": str, "open": bool, "fault": null\|"offline"}` | 0 |
| `agro/event` | panel → Planner | operator / scenariusz | `{"tick": int, "sim_time": str, "event_id": str, "zone": str\|null, "from": str, "to": str, "no_irrigation": bool, "note": str≤300}` | 1 |
| `agro/zone/<zone>/state` | Sensor → Planner | SensorAgent | `{"tick": int, "sim_time": str, "zone": str, "vwc_pct": number, "quality": "ok"\|"stale"}` | 0 |
| `agro/actuators/<id>/set` | agenci → sym | ValveAgent / ResourceAgent | `{"value": …, "agent_id": str, "tick": int, "reason": str, "cmd_id": str}` | 1 |
| `agro/actuators/<id>/ack` | sym → agenci | symulator | `{"cmd_id": str, "tick": int, "sim_time": str, "accepted": bool, "reason": str\|null}` | 1 |
| `agro/agents/<agent_id>/msg` | agent → agent | agent | `{"from": str, "to": str, "type": "resource_status"\|"irrigate"\|"error", "payload": object, "tick": int, "sim_time": str}` | 1 |
| `agro/plan` | Planner → Safety | PlannerAgent | `{"plan_id": str, "variant": "A"\|"B", "created": str, "items": [{"zone", "start", "duration_min": 1…120}], "rationale": str\|null, "tick": int, "sim_time": str}` | 1 |
| `agro/plan/verdict` | Safety → Planner | SafetyAgent | `{"plan_id": str, "verdict": "accept"\|"refuse", "reasons": str[], "tick": int, "sim_time": str}` | 1 |
| `agro/log/decision` | Safety → Logger | SafetyAgent | `{"tick": int, "sim_time": str, "plan_id": str, "variant": "A"\|"B", "verdict": str, "reasons": str[], "latency_ms": int, "tokens_in": int\|null, "tokens_out": int\|null, "fallback": bool}` | 1 |
| `agro/notify` | Planner/Safety → UI | PlannerAgent / SafetyAgent | `{"tick": int, "sim_time": str, "level": "info"\|"warning"\|"critical", "zone": str\|null, "text": str}` | 1 |

## Czujniki

| sensor_id | Jednostka (`unit`) | Zakres | Szum / błędy | Częstotliwość |
| --- | --- | --- | --- | --- |
| `soil_vwc_<zone>` | `pct` | 0…60 | Gauss σ = 1/2/4 p.p.; gubienie 1/5/15% | co krok |
| `soil_temp_<zone>` | `C` | −10…50 | σ = 0,3 °C; gubienie j.w. | co krok |
| `weather_air_temp` | `C` | −20…50 | σ = 0,5 °C | co krok |
| `weather_rh` | `pct` | 0…100 | σ = 2 p.p. | co krok |
| `weather_wind` | `m_s` | 0…30 | σ = 0,5 m/s | co krok |
| `weather_rain` | `mm` | ≥ 0 | gubienie j.w. | co krok |
| `weather_solar` | `W_m2` | 0…1200 | σ = 20 | co krok |

## Aktuatory

| actuator_id | Dozwolone wartości | Efekt w modelu | Odrzucenie, gdy |
| --- | --- | --- | --- |
| `valve_<zone>` | `{"action":"open","duration_min":1…120}` lub `{"action":"close"}` | otwiera zawór na czas; zamyka się sam | nieznana strefa; `duration_min` poza zakresem; `fault`; pompa off |
| `pump_P1` | `true` / `false` | włącza / wyłącza pompę (6 m³/h) | nie-bool; `tank_pct < 5`; `fault` |

## Zasady

- Agent zna świat **tylko** z wiadomości MQTT (żadnego importowania stanu symulatora).
- Akcja nieprawidłowa jest odrzucana i logowana (`"accepted": false`) — to dane do ewaluacji.
- Każdy komunikat aktuatora ma pole `reason` (krótkie uzasadnienie decyzji).
- A i B używają tych samych czujników i aktuatorów; różnica tylko w `PlannerAgent`.
