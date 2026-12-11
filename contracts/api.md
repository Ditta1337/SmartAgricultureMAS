# Kontrakt API: symulator ↔ agenci — Smart Agriculture MAS

To jest umowa między symulatorem a agentami. Oba warianty MAS (klasyczny **A** i z LLM **B**)
korzystają z **tego samego** kontraktu. Zmiana kontraktu po fazie 1 wymaga
krótkiego uzasadnienia w `CHANGELOG.md`.

Prefiks: `agro/` · czas: `sim_time` (ISO-8601) · krok: 15 min = 1 `tick` · strefy: `Z1`…`Z4`  
Wersja: **2** · tagi: `faza-1` (wersja 1), `faza-2` (wersja 2; zmiany w `CHANGELOG.md`)

**[F2]** = temat działa w fazie 2 (obsługuje go symulator). Tematy bez oznaczenia
publikują agenci — będą działać w fazie 3.

## Tematy MQTT

| Temat | Kierunek | Kto publikuje | Treść (JSON) | QoS |
| --- | --- | --- | --- | --- |
| `agro/clock` **[F2]** | sym → agenci | symulator | `{"tick": int, "sim_time": ISO-8601, "scenario": str, "seed": int}` | 0 |
| `agro/control` **[F2]** | sym → agenci | symulator | `{"event": "start"\|"stop", "run_id": str}` | 1 |
| `agro/sensors/<sensor_id>` **[F2]** | sym → agenci | symulator | `{"tick": int, "sim_time": str, "value": number, "unit": "pct"\|"C"\|"m_s"\|"mm"\|"W_m2"}` | 0 |
| `agro/forecast` **[F2]** | sym → Planner | symulator | `{"tick": int, "sim_time": str, "horizon_h": [6,24,48], "rain_mm": number[3], "rain_prob": number[3], "text": str≤300}` | 0 |
| `agro/resource/water` **[F2]** | sym → ResourceAgent | symulator | `{"tick": int, "sim_time": str, "tank_pct": 0…100, "used_today_m3": number, "limit_today_m3": number\|null, "water_left_today_m3": number\|null}` | 0 |
| `agro/device/pump/P1/state` **[F2]** | sym → ResourceAgent | symulator | `{"tick": int, "sim_time": str, "on": bool, "fault": null\|"offline"}` | 0 |
| `agro/device/valve/<zone>/state` **[F2]** | sym → ValveAgent | symulator | `{"tick": int, "sim_time": str, "zone": str, "open": bool, "fault": null\|"offline"}` | 0 |
| `agro/event` **[F2]** | panel → Planner | operator / scenariusz (w F2: symulator z pliku scenariusza) | `{"tick": int, "sim_time": str, "event_id": str, "zone": str\|null, "from": str, "to": str, "no_irrigation": bool, "note": str≤300}` | 1 |
| `agro/zone/<zone>/state` | Sensor → Planner | SensorAgent | `{"tick": int, "sim_time": str, "zone": str, "vwc_pct": number, "quality": "ok"\|"stale"}` | 0 |
| `agro/actuators/<id>/set` **[F2]** | agenci → sym | ValveAgent / ResourceAgent | `{"value": …, "agent_id": str, "tick": int, "reason": str, "cmd_id": str}` | 1 |
| `agro/actuators/<id>/ack` **[F2]** | sym → agenci | symulator | `{"cmd_id": str\|null, "tick": int, "sim_time": str, "accepted": bool, "reason": str\|null}` | 1 |
| `agro/agents/<agent_id>/msg` | agent → agent | agent | `{"from": str, "to": str, "type": "resource_status"\|"irrigate"\|"error", "payload": object, "tick": int, "sim_time": str}` | 1 |
| `agro/plan` | Planner → Safety | PlannerAgent | `{"plan_id": str, "variant": "A"\|"B", "created": str, "items": [{"zone", "start", "duration_min": 1…120}], "rationale": str\|null, "tick": int, "sim_time": str}` | 1 |
| `agro/plan/verdict` | Safety → Planner | SafetyAgent | `{"plan_id": str, "verdict": "accept"\|"refuse", "reasons": str[], "tick": int, "sim_time": str}` | 1 |
| `agro/log/decision` | Safety → Logger | SafetyAgent | `{"tick": int, "sim_time": str, "plan_id": str, "variant": "A"\|"B", "verdict": str, "reasons": str[], "latency_ms": int, "tokens_in": int\|null, "tokens_out": int\|null, "fallback": bool}` | 1 |
| `agro/notify` | Planner/Safety → UI | PlannerAgent / SafetyAgent | `{"tick": int, "sim_time": str, "level": "info"\|"warning"\|"critical", "zone": str\|null, "text": str}` | 1 |

Kadencja **[F2]**: `agro/clock`, czujniki, `agro/resource/water` i stany urządzeń — co krok;
`agro/forecast` — co 4 kroki (1 h); `agro/event` — w chwili z pliku scenariusza.
W jednym kroku symulator publikuje najpierw `agro/clock`, potem resztę.

## Tematy symulatora poza `agro/` (nie dla agentów) [F2]

Agenci **nie subskrybują** tych tematów — znają świat tylko z `agro/#`.

| Temat | Kierunek | Treść (JSON) | Po co |
| --- | --- | --- | --- |
| `sim/inject` | operator → sym | awaria: `{"type": "pump_offline"\|"valve_offline"\|"sensor_stuck"\|"sensor_offline", "target": str, "duration_ticks": int?}`; `{"type": "clear", "target": str\|"all"}`; `{"type": "set_disturbance", "name": str, "params": object}`; `{"type": "pause"\|"resume"}`; `{"type": "set_speed", "tick_real_seconds": number}` | zakłócenia na żywo (demo), narzędzie `simulator/inject.py` |
| `sim/inject/ack` | sym → operator | `{"tick", "sim_time", "spec": object, "accepted": bool, "reason": str\|null}` | potwierdzenie wstrzyknięcia |
| `sim/truth/state` | sym → wizualizator / ewaluacja | rekord `state` z logu prawdy (patrz `docs/simulator.md`) | prawdziwy stan na żywo |
| `sim/truth/event` | sym → wizualizator / ewaluacja | rekordy `fault`, `command`, `forecast`, `disturbance_set`, … z logu prawdy | zdarzenia i zakłócenia na żywo |

## Czujniki

| sensor_id | Jednostka (`unit`) | Zakres | Szum / błędy | Częstotliwość |
| --- | --- | --- | --- | --- |
| `soil_vwc_<zone>` | `pct` | 0…60 | Gauss σ = 1/2/4 p.p.; gubienie 1/5/15% | co krok |
| `soil_temp_<zone>` | `C` | −10…50 | σ = 0,3 °C; gubienie j.w. | co krok |
| `weather_air_temp` | `C` | −20…50 | σ = 0,5 °C | co krok |
| `weather_rh` | `pct` | 0…100 | σ = 2 p.p. | co krok |
| `weather_wind` | `m_s` | 0…30 | σ = 0,5 m/s | co krok |
| `weather_rain` | `mm` | ≥ 0 | gubienie j.w. | co krok (suma z ostatniego kroku) |
| `weather_solar` | `W_m2` | 0…1200 | σ = 20 | co krok |

Opóźniony odczyt (zakłócenie „opóźnienie”) przychodzi później, ale z **oryginalnym**
`tick` i `sim_time` pomiaru — agent może go rozpoznać jako nieaktualny. Zgubiona próbka
nie jest publikowana wcale.

## Aktuatory

| actuator_id | Dozwolone wartości | Efekt w modelu | Odrzucenie, gdy |
| --- | --- | --- | --- |
| `valve_<zone>` | `{"action":"open","duration_min":1…120}` lub `{"action":"close"}` | otwiera zawór na czas; zamyka się sam | nieznana strefa; `duration_min` poza zakresem; `fault`; pompa off |
| `pump_P1` | `true` / `false` | włącza / wyłącza pompę (6 m³/h) | nie-bool; `tank_pct < 5`; `fault`; wyczerpany limit dobowy |

Woda płynie tylko, gdy pompa jest włączona, sprawna i co najmniej jeden zawór jest otwarty;
przepływ 6 m³/h dzieli się po równo między otwarte zawory. Ponowne `open` na otwartym zaworze
ustawia nowy czas. Komendy z jednego kroku symulator wykonuje w kolejności: najpierw pompa,
potem zawory (Z1…Z4), w obrębie urządzenia — w kolejności nadejścia.

### Walidacja komend [F2]

Symulator nie ufa agentom: każda wiadomość na `agro/actuators/<id>/set` dostaje dokładnie
jedno `ack` na `agro/actuators/<id>/ack`. Wiadomość musi mieć **dokładnie** pola `value`,
`agent_id` (str ≤ 64), `tick` (int), `reason` (niepusty str ≤ 300), `cmd_id` (str ≤ 64, unikalny
w przebiegu). Komenda jest przetwarzana na początku następnego kroku.

| `reason` w ack (`accepted: false`) | Kiedy |
| --- | --- |
| `invalid_json` | treść nie jest poprawnym JSON-em |
| `payload_not_object` | JSON nie jest obiektem |
| `missing_field:<pole>` / `invalid_field:<pole>` / `unexpected_field:<pole>` | brak pola, zły typ, nadmiarowe pole |
| `reason_too_long` | `reason` > 300 znaków |
| `tick_in_future` / `stale_command` | `tick` większy od bieżącego / starszy niż 4 kroki |
| `duplicate_cmd_id` | `cmd_id` już przyjęty w tym przebiegu |
| `unknown_actuator` / `unknown_zone` | nieznane urządzenie / strefa |
| `value_must_be_bool` / `value_must_be_object` | zły typ `value` |
| `unknown_action` / `unexpected_field_in_value` | `action` inne niż `open`/`close`, nadmiarowe pola w `value` |
| `duration_not_integer` / `duration_out_of_range` | `duration_min` nie jest liczbą całkowitą / poza 1…120 |
| `device_fault` | urządzenie ma awarię (`fault: "offline"`) |
| `pump_off` | `open` zaworu przy wyłączonej pompie |
| `tank_low` | włączenie pompy przy `tank_pct < 5` |
| `daily_limit_reached` | włączenie pompy przy wyczerpanym limicie dobowym |
| `device_error` | losowa awaria wykonania komendy zaworu (zakłócenie `valve_cmd_failure`) |

Przy `invalid_json` / `payload_not_object` pole `cmd_id` w ack ma wartość `null`.

## Zasady

- Agent zna świat **tylko** z wiadomości MQTT `agro/#` (żadnego importowania stanu symulatora,
  żadnej subskrypcji `sim/#`, żadnego czytania `runs/`).
- Akcja nieprawidłowa jest odrzucana i logowana (`"accepted": false`) — to dane do ewaluacji.
- Każdy komunikat aktuatora ma pole `reason` (krótkie uzasadnienie decyzji).
- A i B używają tych samych czujników i aktuatorów; różnica tylko w `PlannerAgent`.
