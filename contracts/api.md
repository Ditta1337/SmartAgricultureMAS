# Kontrakt API: symulator ↔ agenci — Smart Agriculture MAS

To jest umowa między symulatorem a agentami. Oba warianty MAS (klasyczny **A** i z LLM **B**)
korzystają z **tego samego** kontraktu. Zmiana kontraktu po fazie 1 wymaga
krótkiego uzasadnienia w `CHANGELOG.md`.

Prefiks: `agro/` · czas: `sim_time` (ISO-8601) · krok: 15 min = 1 `tick` · strefy: `Z1`…`Z4`  
Wersja: **3** · tagi: `faza-1` (wersja 1), `faza-2` (wersja 2), `faza-3` (wersja 3; zmiany w `CHANGELOG.md`)

**[F2]** = temat działa od fazy 2 (obsługuje go symulator). **[F3]** = temat publikują agenci
wariantu A od fazy 3 (`agents/`). Rozmowy agentów opisuje sekcja [Protokół agentów](#protokół-agentów-f3).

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
| `agro/zone/<zone>/state` **[F3]** | Sensor → Planner | SensorAgent | `{"tick": int, "sim_time": str, "zone": str, "vwc_pct": number\|null, "quality": "ok"\|"stale"\|"faulty", "source": "sensor"\|"corrected"\|"model", "fault": null\|"stuck"\|"drift", "age_ticks": int\|null, "raw_pct": number\|null}` | 0 |
| `agro/actuators/<id>/set` **[F2]** | agenci → sym | ValveAgent / ResourceAgent | `{"value": …, "agent_id": str, "tick": int, "reason": str, "cmd_id": str}` | 1 |
| `agro/actuators/<id>/ack` **[F2]** | sym → agenci | symulator | `{"cmd_id": str\|null, "tick": int, "sim_time": str, "accepted": bool, "reason": str\|null}` | 1 |
| `agro/agents/<agent_id>/msg` **[F3]** | agent → agent | każdy agent | koperta protokołu (niżej), `to` = `<agent_id>` | 1 |
| `agro/plan` **[F3]** | Planner → Safety | PlannerAgent | koperta: `performative: "propose"`, `type: "plan"`, `content` = plan (niżej) | 1 |
| `agro/plan/verdict` **[F3]** | Safety → Planner | SafetyAgent | koperta: `performative: "accept"\|"reject"`, `type: "verdict"`, `content: {"plan_id": str, "verdict": "accept"\|"refuse", "reasons": str[]}` | 1 |
| `agro/log/decision` **[F3]** | Safety → Logger | SafetyAgent | `{"tick": int, "sim_time": str, "plan_id": str, "variant": "A"\|"B", "policy": str, "verdict": str, "reasons": str[], "items": int, "rationale": str\|null, "latency_ms": int\|null, "tokens_in": int\|null, "tokens_out": int\|null, "fallback": bool}` | 1 |
| `agro/notify` **[F3]** | agenci → UI | każdy agent | `{"tick": int, "sim_time": str, "level": "info"\|"warning"\|"critical", "zone": str\|null, "text": str≤300, "agent_id": str}` | 1 |

Kadencja **[F2]**: `agro/clock`, czujniki, `agro/resource/water` i stany urządzeń — co krok;
`agro/forecast` — co 4 kroki (1 h); `agro/event` — w chwili z pliku scenariusza.
W jednym kroku symulator publikuje najpierw `agro/clock`, potem resztę.
Przy zakłóceniu `device_delay` stan urządzeń i zbiornika może dojść 1–2 kroki później,
z **oryginalnym** `tick` (jak opóźnione odczyty czujników).

**Tryb synchroniczny** (`--sync`, konfiguracja `sync`): symulator przechodzi do następnego kroku
dopiero, gdy na `agro/#` przez `sync.idle_ms` (domyślnie 50 ms) nie pojawi się żadna wiadomość
agentów (tematy, których symulator sam nie publikuje), najdłużej `sync.max_ms`. Agenci nie robią
nic dodatkowego — po prostu odpowiadają na wiadomości. Cały łańcuch decyzji (Sensor → Planner →
Safety → Valve) wchodzi wtedy do tego samego kroku niezależnie od obciążenia komputera, więc
przebieg z agentami jest powtarzalny. W fazie 4 `sync.max_ms` musi być większe niż timeout LLM.

## Tematy symulatora poza `agro/` (nie dla agentów) [F2]

Agenci **nie subskrybują** tych tematów — znają świat tylko z `agro/#`.

| Temat | Kierunek | Treść (JSON) | Po co |
| --- | --- | --- | --- |
| `sim/inject` | operator → sym | awaria: `{"type": "pump_offline"\|"valve_offline"\|"sensor_stuck"\|"sensor_offline", "target": str, "duration_ticks": int?}`; `{"type": "clear", "target": str\|"all"}`; `{"type": "set_disturbance", "name": str, "params": object}`; fałszywa prognoza: `{"type": "phantom_forecast", "in_h": 0…48, "mm": number, "duration_h": number?}`; `{"type": "pause"\|"resume"}`; `{"type": "set_speed", "tick_real_seconds": number}` | zakłócenia na żywo (demo), narzędzie `simulator/inject.py` |
| `sim/inject/ack` | sym → operator | `{"tick", "sim_time", "spec": object, "accepted": bool, "reason": str\|null}` | potwierdzenie wstrzyknięcia |
| `sim/truth/state` | sym → wizualizator / ewaluacja | rekord `state` z logu prawdy (patrz `docs/simulator.md`) | prawdziwy stan na żywo |
| `sim/truth/event` | sym → wizualizator / ewaluacja | rekordy `fault`, `command`, `forecast`, `disturbance_set`, `phantom_forecast`, … z logu prawdy | zdarzenia i zakłócenia na żywo |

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

**Format powodu:** `kod:pole=wartość (podpowiedź)` — część przed pierwszym `:` to stały kod
(agent porównuje `reason.split(":")[0]`), reszta mówi, **które pole i jaka wartość** są złe oraz
czego symulator oczekuje, np. `out_of_range:value.duration_min=360 (1..120)`. Pola zagnieżdżone
w `value` mają ścieżkę `value.<pole>`.

**Kolejność sprawdzania** (zatrzymuje się na pierwszym błędzie): 1) JSON i pola koperty,
2) urządzenie, strefa, typ i zakres `value`, 3) świeżość (`tick`) i duplikat `cmd_id`,
4) stan świata (awaria, pompa, zbiornik, limit). Błędna komenda nigdy nie dostaje więc powodu
opisującego stan urządzenia.

| Kod `reason` (`accepted: false`) | Przykład | Kiedy |
| --- | --- | --- |
| `invalid_json` | `invalid_json:Expecting value (pos 0)` | treść nie jest poprawnym JSON-em |
| `invalid_type` | `invalid_type:payload=[1] (expected object)`, `invalid_type:value=1 (expected true\|false)`, `invalid_type:value.duration_min=10.5 (expected integer)` | zły typ pola |
| `missing_field` | `missing_field:reason`, `missing_field:value.duration_min` | brak wymaganego pola |
| `unexpected_field` | `unexpected_field:priority`, `unexpected_field:value.speed` | nadmiarowe pole |
| `empty_field` | `empty_field:reason` | pusty / sam biały znak |
| `too_long` | `too_long:reason (len 301, max 300)` | przekroczona długość |
| `unknown_actuator` | `unknown_actuator:heater_1 (known: pump_P1, valve_Z1, …)` | nieznane urządzenie |
| `unknown_zone` | `unknown_zone:Z9 (known: Z1, Z2, Z3, Z4)` | nieznana strefa zaworu |
| `unknown_action` | `unknown_action:value.action="flood" (expected open\|close)` | nieznana akcja zaworu |
| `out_of_range` | `out_of_range:value.duration_min=360 (1..120)` | wartość poza zakresem |
| `tick_in_future` | `tick_in_future:tick=120 (now 100)` | `tick` większy od bieżącego |
| `stale_command` | `stale_command:tick=80 (now 100, max age 4)` | komenda starsza niż `validation.max_cmd_age_ticks` kroków (konfiguracja symulatora, domyślnie 4) |
| `duplicate_cmd_id` | `duplicate_cmd_id:"planner-17"` | `cmd_id` już przyjęty w tym przebiegu |
| `device_fault` | `device_fault` | urządzenie ma awarię (`fault: "offline"`) |
| `pump_off` | `pump_off` | `open` zaworu przy wyłączonej pompie |
| `tank_low` | `tank_low` | włączenie pompy przy `tank_pct < 5` |
| `daily_limit_reached` | `daily_limit_reached` | włączenie pompy przy wyczerpanym limicie dobowym |
| `device_error` | `device_error` | losowa awaria wykonania komendy zaworu (zakłócenie `valve_cmd_failure`) |

Kody stanu świata (ostatnie pięć) nie mają dopisków — ich znaczenie jest jednoznaczne.
Przy `invalid_json` i `invalid_type:payload` pole `cmd_id` w ack ma wartość `null`.

## Zasady

- Agent zna świat **tylko** z wiadomości MQTT `agro/#` (żadnego importowania stanu symulatora,
  żadnej subskrypcji `sim/#`, żadnego czytania `runs/`).
- Akcja nieprawidłowa jest odrzucana i logowana (`"accepted": false`) — to dane do ewaluacji.
- Każdy komunikat aktuatora ma pole `reason` (krótkie uzasadnienie decyzji).
- A i B używają tych samych czujników i aktuatorów; różnica tylko w `PlannerAgent`.

## Protokół agentów [F3]

Agenci rozmawiają wyłącznie przez broker. Każda wiadomość agent → agent (`agro/agents/<id>/msg`,
`agro/plan`, `agro/plan/verdict`) ma tę samą kopertę:

```json
{"performative": "request", "from": "planner", "to": "resource", "conversation_id": "c-A-120",
 "type": "water_budget", "content": {...}, "tick": 120, "sim_time": "2027-07-02T06:00:00"}
```

- `performative`: `request` · `agree` · `refuse` · `propose` · `accept` · `reject` · `inform` · `failure`
- `conversation_id`: wszystkie wiadomości jednej rozmowy (jednego cyklu decyzji) mają ten sam identyfikator,
  odpowiedź zawsze go powtarza.
- `content`: treść zależna od `type` (tabela niżej). Teksty w `reason` ≤ 300 znaków.

Identyfikatory agentów: `sensor_<zone>` (×4), `planner`, `safety`, `resource`, `valve_<zone>` (×4), `logger`.

| `type` | Rozmowa | Performatywy | `content` |
| --- | --- | --- | --- |
| `water_budget` | Planner → Resource: prośba o wodę na dawki | `request` | `{"items": [{"zone", "duration_min", "priority": number, "volume_m3": number}]}` |
| | Resource → Planner: przydział (może być mniejszy) albo odmowa | `propose` / `refuse` | `{"items": [{"zone", "duration_min", "volume_m3"}], "water_left_today_m3": number\|null, "tank_pct": number\|null, "reason": str}` |
| | Planner → Resource: przyjęcie przydziału (rezerwacja, włączenie pompy) albo rezygnacja | `accept` / `reject` | `{"plan_id": str, "items": [...], "reason": str}` |
| `plan` | Planner → Safety (`agro/plan`) | `propose` | plan: `{"plan_id": str, "variant": "A"\|"B", "created": str, "items": [{"zone": str, "start": ISO-8601, "duration_min": 1…120}], "rationale": str\|null, "meta": {"policy": str, "latency_ms": int\|null, "tokens_in": int\|null, "tokens_out": int\|null, "fallback": bool}}` |
| `verdict` | Safety → Planner (`agro/plan/verdict`) | `accept` / `reject` | `{"plan_id": str, "verdict": "accept"\|"refuse", "reasons": str[]}` |
| `irrigate` | Planner → ValveAgent: wykonaj dawkę | `request` | `{"plan_id": str, "zone": str, "start": ISO-8601, "duration_min": 1…120, "reason": str}` |
| | ValveAgent → Planner: przyjmuję / odmawiam | `agree` / `refuse` | `{"plan_id": str, "zone": str, "reason": str\|null}` |
| | ValveAgent → Planner: wynik komendy w symulatorze | `inform` / `failure` | `{"plan_id": str, "zone": str, "cmd_id": str, "reason": str\|null}` |

Przebieg jednego cyklu decyzji (co `planner.decision_every_ticks` kroków, `agents/config.json`):

1. Planner: przekonania → `decide(beliefs)` (polityka z `planner.policy`, w A `rules`) → lista dawek.
2. `request water_budget` → Resource: `propose` (przydział według priorytetu, przy braku wody dawki
   skrócone lub pominięte) albo `refuse` (awaria pompy, pusty zbiornik, limit wyczerpany).
3. `propose plan` na `agro/plan` → Safety: `accept` albo `reject` z listą powodów na `agro/plan/verdict`.
   Po `reject` Planner usuwa dawki wskazane w powodach i proponuje plan jeszcze raz (najwyżej raz).
4. Po `accept`: Planner → Resource `accept` (rezerwacja wody, Resource włącza `pump_P1`),
   Planner → `valve_<zone>` `request irrigate`; ValveAgent wysyła komendę do symulatora i raportuje wynik.
5. Brak odpowiedzi w `planner.reply_timeout_ticks` krokach kończy cykl bez wykonania (bez walidacji
   nic nie trafia do aktuatorów) i daje `agro/notify` o niedziałającym agencie.

Kodowanie powodów odrzucenia planu (`reasons`): `<kod>` albo `<kod>:<strefa lub pole>[=wartość]`, np.
`duration_out_of_range:Z1=140`, `no_irrigation_window:Z2`, `too_many_open_valves:3>2`, `stale_plan:6`,
`missing_field:items[0].duration_min`, `water_limit:12.0>5.5`.

Kto publikuje na `agro/actuators/#`: tylko `resource` (`pump_P1`) i `valve_<zone>` (swój zawór).
Plan (także z LLM w fazie 4) nigdy nie trafia do aktuatorów bez `accept` od SafetyAgent.
