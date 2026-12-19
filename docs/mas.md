# Wariant A — klasyczny MAS (faza 3)

Kod: `agents/` · autor części: Artur Dwornik · kontrakt: `contracts/api.md` (wersja 3, [Protokół agentów](../contracts/api.md#protokół-agentów-f3)).

## Agenci i role

12 procesów, każdy z własnym klientem MQTT. Świat znają tylko z `agro/#`. Uruchamia je razem
`python agents/run_mas.py` (albo każdego osobno: `python agents/<plik> [--zone Zx]`).

| Agent (`agent_id`) | Plik | Rola |
| --- | --- | --- |
| SensorAgent ×4 (`sensor_Z1`…) | `sensor_agent.py` | przekonanie o wilgotności strefy: filtr szumu, wiek odczytu, model bilansu wody, wykrywanie zawieszenia i dryftu czujnika → `agro/zone/<z>/state` |
| PlannerAgent (`planner`) | `planner_agent.py` | przekonania o polu, cykl decyzji co `planner.decision_every_ticks`, wywołuje `policy.decide(beliefs)`, prowadzi rozmowy z Resource, Safety i zaworami |
| SafetyAgent (`safety`) | `safety_agent.py` | deterministyczny walidator każdego planu (reguły z `docs/llm.md`), werdykt + `agro/log/decision` |
| ResourceAgent (`resource`) | `resource_agent.py` | woda i pompa P1: przydział wody według priorytetu, rezerwacje, włącza/wyłącza pompę |
| ValveAgent ×4 (`valve_Z1`…) | `valve_agent.py` | wykonuje dawki w swojej strefie, reaguje na odrzucenia, sam zamyka zawór w oknie `no_irrigation` |
| LoggerAgent (`logger`) | `logger_agent.py` | zapis rozmów do `runs/<run_id>/agents.jsonl` i podsumowania komunikacji (M6) do `agents_summary.json` |

Na `agro/actuators/#` publikują tylko `resource` (pompa) i `valve_<z>` (swój zawór).

## Protokół i przykład jednej rozmowy

Koperta: `performative`, `from`, `to`, `conversation_id`, `type`, `content`, `tick`, `sim_time`.
Prawdziwa rozmowa z przebiegu S4 (seed 1, tick 12, limit 60 m³/dobę) z `runs/<run_id>/agents.jsonl`,
skrócona o `tick` i `sim_time`. Resource przy racjonowaniu limitu daje cały przepływ strefie Z2,
a Z4 czeka na kolejny cykl:

```json
{"performative": "request", "from": "planner", "to": "resource", "conversation_id": "c-A-12", "type": "water_budget",
 "content": {"items": [{"zone": "Z2", "duration_min": 60, "priority": 0.627, "volume_m3": 3.0},
                       {"zone": "Z4", "duration_min": 60, "priority": 0.416, "volume_m3": 3.0}]}}
{"performative": "propose", "from": "resource", "to": "planner", "conversation_id": "c-A-12", "type": "water_budget",
 "content": {"items": [{"zone": "Z2", "duration_min": 47, "volume_m3": 4.7}], "water_left_today_m3": 50.3, "tank_pct": 88.83,
             "reason": "na ten cykl 4.7 m³ (47 min pompy): cały przepływ dla Z2 (najwyższy priorytet)"}}
{"performative": "propose", "from": "planner", "to": "safety", "conversation_id": "c-A-12", "type": "plan",
 "content": {"plan_id": "p-A-12-1", "variant": "A", "created": "2027-07-01T03:00:00",
             "items": [{"zone": "Z2", "start": "2027-07-01T03:00:00", "duration_min": 47}],
             "rationale": "Z2: noc: zraszanie z wyprzedzeniem, vwc=24.9; Z4: vwc=21.3, dolewam do 26.0 | resource ograniczył Z2,Z4: ...",
             "meta": {"policy": "rules", "latency_ms": 0, "tokens_in": null, "tokens_out": null, "fallback": false}}}
{"performative": "accept", "from": "safety", "to": "planner", "conversation_id": "c-A-12", "type": "verdict",
 "content": {"plan_id": "p-A-12-1", "verdict": "accept", "reasons": []}}
{"performative": "accept", "from": "planner", "to": "resource", "conversation_id": "c-A-12", "type": "water_budget",
 "content": {"plan_id": "p-A-12-1", "items": [{"zone": "Z2", "start": "2027-07-01T03:00:00", "duration_min": 47}], "reason": "plan zaakceptowany przez Safety"}}
{"performative": "request", "from": "planner", "to": "valve_Z2", "conversation_id": "c-A-12", "type": "irrigate",
 "content": {"plan_id": "p-A-12-1", "zone": "Z2", "start": "2027-07-01T03:00:00", "duration_min": 47,
             "reason": "p-A-12-1: noc: zraszanie z wyprzedzeniem, vwc=24.9"}}
{"performative": "agree", "from": "valve_Z2", "to": "planner", "conversation_id": "c-A-12", "type": "irrigate",
 "content": {"plan_id": "p-A-12-1", "zone": "Z2", "reason": null}}
{"performative": "inform", "from": "valve_Z2", "to": "planner", "conversation_id": "c-A-12", "type": "irrigate",
 "content": {"plan_id": "p-A-12-1", "zone": "Z2", "cmd_id": "valve_Z2-11e705-1", "reason": null}}
```

```
Planner        Resource        Safety        ValveAgent        Symulator
  |-- request ---->|              |               |                 |
  |<-- propose ----|              |               |                 |
  |-- propose plan -------------->|               |                 |
  |<-- accept / reject -----------|               |                 |
  |-- accept ----->|-- pump_P1 = true ----------------------------->|
  |-- request irrigate ------------------------->|                 |
  |<-- agree -------------------------------------|-- valve open -->|
  |<-- inform / failure --------------------------|<---- ack -------|
```

## Mechanizmy koordynacji

1. **Podział zasobu (negocjacja Planner ↔ Resource).** Planner prosi o wodę na dawki z priorytetami.
   Resource odpowiada przydziałem. Przy limicie dobowym rozkłada pozostałą wodę na resztę doby
   (na cykl najwyżej `resource.ration_factor` × równy podział). Gdy wody na cykl jest za mało, nie dzieli
   przepływu po równo, tylko daje całą pompę strefie o najwyższym priorytecie i skraca jej dawkę. Planner przyjmuje
   przydział dopiero po akceptacji Safety, wtedy Resource rezerwuje wodę i włącza pompę.
2. **Walidacja planu (Planner ↔ Safety).** Plan nie trafia do zaworów bez `accept`. Po `reject`
   Planner usuwa wskazane strefy i proponuje plan jeszcze raz (raz); powody mają postać
   `kod:strefa=wartość`, więc da się je przetworzyć automatycznie (w fazie 4 dostanie je LLM).
3. **Delegowanie dawek (Planner → ValveAgent).** `request` → `agree`/`refuse` → `inform`/`failure`.
   Brak odpowiedzi w `reply_timeout_ticks` krokach = agent niedostępny: strefa jest pomijana przez
   8 kroków i jest ostrzeżenie na `agro/notify`.

Konflikt o zawory (maks. 2 naraz) rozstrzyga Planner priorytetem `priority × deficyt względny`
(+1 dla stanu krytycznego), a Safety pilnuje limitu także względem dawek z poprzednich planów.

## Najważniejsze reguły decyzyjne (`agents/policies/rules.py`, `policy: rules`)

- **Histereza:** nawadniaj, gdy wilgotność < START; kontynuuj, dopóki < STOP (progi w `agents/config.json`).
- **Okno nocne 22–6:** strefy zraszane (Z1, Z2) nocą dostają dawkę z wyprzedzeniem (START + 1,5 p.p.).
- **Wiatr:** zraszanie w dzień przy wietrze > 6 m/s jest odkładane na noc (poza stanem krytycznym).
- **Prognoza:** pomiń dawkę, gdy w 24 h ≥ 5 mm z p ≥ 0,7 (poza stanem krytycznym = < θ_stress + 1).
- **Bez danych nie decydujemy:** strefa bez stanu młodszego niż `max_state_age_ticks` (2 h) jest pomijana.
- **Awarie i zasoby:** awaria pompy, zaworu, wyczerpany limit, okno `no_irrigation` → brak dawki z powodem.
- Kadencja `planner.decision_every_ticks` (domyślnie 4 = 1 h, ta sama w fazie 4), dawka = kadencja
  (60 min), więc przy ciągłym nawadnianiu kolejna komenda wchodzi dokładnie po zamknięciu poprzedniej.

Moduł decyzyjny jest wymienny: `decide(beliefs) → {items, rationale, notes}` w `agents/policies/`,
wybierany kluczem `planner.policy`. Faza 4 dopisuje `policies/llm.py` i wpis w `POLICIES`.

## Niepewność i awarie

| Sytuacja | Co robi system |
| --- | --- |
| szum (σ do 4 p.p.) | mediana 4 ostatnich odczytów + filtr komplementarny z modelem bilansu wody (`sensor.gain`) |
| zgubione / opóźnione odczyty | odczyty porządkowane po `tick` pomiaru; brak odczytu przez 8 kroków → `quality: stale`, wartość z modelu |
| zawieszony czujnik (S5) | 6 identycznych odczytów → `fault: stuck`, wartość z modelu, ostrzeżenie |
| dryft czujnika (S2–S5, Z2) | bez wody gleba nie może robić się wilgotniejsza: istotny trend odczytów (po odjęciu parowania) w okresach bez wody → `fault: drift`, odczyty korygowane o oszacowane tempo |
| odrzucenie komendy | `device_error`, `pump_off`, `stale_command`: najwyżej 2 ponowienia; `device_fault`: zawór oznaczony jako niesprawny; błędy formatu: bez ponowień; pompa: `tank_low`/`daily_limit_reached`/`device_fault` → przerwa 4 kroki |
| zabity proces agenta | Safety: brak werdyktu = brak wykonania; Sensor: strefa pomijana; Valve/Resource: timeout rozmowy + `agro/notify` |

## Odstępstwa od fazy 1

| Faza 1 | Faza 3 | Powód |
| --- | --- | --- |
| Planner A co 15 min, B co 1 h | wspólna kadencja w configu, domyślnie 1 h | wymaganie fazy 3: ta sama kadencja w A i B; dawka 60 min i tak pokrywa cały cykl |
| plan na 24 h | plan na bieżący cykl (start teraz); schemat i Safety przyjmują `start` do 24 h naprzód, ValveAgent umie odłożyć start | reguły A reagują na bieżący stan; LLM w fazie 4 może planować dalej bez zmiany protokołu |
| SensorAgent: mediana + `quality ok/stale` | także model bilansu wody, `stuck`/`drift`, korekta dryftu | bez tego wariant A nie radzi sobie z S5 i dryftem Z2 |
| SafetyAgent po stronie Iwo | napisany w fazie 3 (Artur), reguły z `docs/llm.md` | bez walidatora plan A nie mógłby być wykonany; w fazie 4 te same reguły sprawdzają LLM |
| `agro/agents/<id>/msg` z `type` + `payload` | koperta z performatywem i `conversation_id` | wymaganie fazy 3 (zmiana w `CHANGELOG.md`) |
| ACL brokera (aktuatory tylko Valve/Resource) | zasada w kontrakcie, broker bez ACL | Mosquitto z ACL wymaga kont użytkowników dla każdego procesu; zostawiamy na później |

## Gdzie wariant A radzi sobie źle (kandydaci na hipotezy fazy 4)

Orientacyjnie, harness offline (`tests/mas_harness.py`) na symulatorze z fazy 3, 14 dni, seedy 1–5,
średnia ± odch. std. (ewaluacja przez MQTT jedną komendą: `python eval/run_eval.py --variants mas regulowy brak`):

| Scenariusz | MAS: M3 stres [strefo-h] | MAS: M1 [m³/ha] | agent z fazy 2: M3 | agent z fazy 2: M1 |
| --- | --- | --- | --- | --- |
| S1 normalny sezon | 0,0 ± 0,0 | 646 ± 56 | 0,0 ± 0,0 | 746 ± 59 |
| S2 prognoza deszczu | 0,0 ± 0,0 | 642 ± 28 | 179,5 ± 19,1 | 582 ± 34 |
| S3 upał i wiatr | 98,5 ± 80,8 | 821 ± 36 | 249,9 ± 1,6 | 746 ± 70 |
| S4 niedobór i awaria | 110,0 ± 78,8 | 400 ± 20 | 203,4 ± 2,8 | 418 ± 4 |
| S5 zawodne czujniki | 55,1 ± 79,5 | 724 ± 58 | 273,6 ± 69,1 | 617 ± 217 |

Duży rozrzut MAS wynika z pojedynczych seedów: w S3 (seed 2) zbiornik spada poniżej 5% i Resource
odmawia wody, w S5 (seed 3) dryft czujnika Z2 jest wykryty dopiero po ok. 165 odczytach.

- **Upał (S3):** reguły reagują dopiero na spadek wilgotności; pompa (6 m³/h) nie nadąża w dzień,
  zraszanie jest wstrzymywane przez wiatr, a zbiornik potrafi się opróżnić (`tank_low`). Lepsze byłoby planowanie z wyprzedzeniem na podstawie
  prognozy temperatury i ET (H2).
- **Korekta dryftu:** SensorAgent szacuje tylko tempo dryftu i liczy korektę od swojego pierwszego
  odczytu. Jeśli dryft zaczął się później (albo agent wystartował w trakcie przebiegu), w `vwc_pct`
  zostaje stałe przesunięcie — z samego czujnika nie da się ustalić, kiedy dryft się zaczął.
- **Niedobór wody (S4):** racjonowanie limitu jest proste (równy podział na resztę doby × 2),
  bez planu na całą dobę, prognozy upału i fazy wzrostu. Strefa Z2 z dryfującym czujnikiem zostaje niedolana,
  zanim dryft zostanie wykryty (ok. 2,5 doby).
- **Prognoza deszczu (S2):** MAS zużywa w S2 więcej wody niż agent z fazy 2 (który przez dryft czujnika
  nie podlewał Z2). Reguła „≥ 5 mm, p ≥ 0,7” jest zero-jedynkowa: nie skraca dawki przed mniejszym
  deszczem i nie odróżnia fałszywej prognozy — tu jest miejsce na H1 (−15% wody).
- **Wysoki szum (S5):** przy σ = 4 p.p. dryft wykrywa się po kilku dobach, a jego tempo jest
  oszacowane z błędem ±0,5 p.p./dobę.
