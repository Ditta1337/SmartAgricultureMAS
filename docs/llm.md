# Rola LLM w fazie 4 (wariant B)

W fazie 4 porównujemy dwa warianty MAS na tym samym kontrakcie (`contracts/api.md`).
Różnica między dwoma wariantami dotyczy tylko `PlannerAgent`: w wariancie A decyzje
wynikają z reguł (progi, histereza, okno nocne), w B plan proponuje LLM.
Pozostali agenci działają bez zmian. LLM nie ma dostępu do aktuatorów
— publikuje wyłącznie na `agro/plan`; komendy do zaworów i pompy wysyłają
ValveAgent / ResourceAgent dopiero po akceptacji planu.

## Co LLM proponuje

Planner zbiera snapshot kontekstu (stany stref, prognoza, woda, urządzenia),
historię z ostatnich 24 h oraz ewentualne notatki z `agro/event`. Do modelu trafia
prompt z rolą, politykami stref i schematem JSON. Oczekiwana odpowiedź to plan
w formacie tematu `agro/plan`, na przykład:

```json
{
  "plan_id": "p-120",
  "variant": "B",
  "created": "2026-07-05T22:00:00",
  "items": [
    { "zone": "Z3", "start": "2026-07-05T22:00:00", "duration_min": 25 }
  ],
  "rationale": "Z3 poniżej progu; nawadnianie nocą ze względu na wiatr w dzień",
  "tick": 120,
  "sim_time": "2026-07-05T22:00:00"
}
```

`items` to lista dawek: strefa `Z1`…`Z4`, czas startu oraz `duration_min`
w zakresie 1…120. Pole `rationale` jest wymagane w B (w przeciwieństwie do A).
LLM jest wywoływany co tick (15 min). Temperaturę modelu ustawiamy na 0;
odpowiedzi są cache’owane po hashu snapshotu, żeby przy tym samym stanie
uniknąć powtórnych wywołań i poprawić powtarzalność przebiegów.

## Walidacja

Plan z LLM (tak samo jak plan z reguł) trafia do SafetyAgent. Agent sprawdza
zgodność ze schematem JSON, poprawność stref i czasów, zakres `duration_min`
(1…120), limit najwyżej 2 otwartych zaworów naraz oraz limit wody. Werdykt
publikowany jest na `agro/plan/verdict` (`accept` albo `refuse` z listą `reasons`).

Po akceptacji ValveAgent / ResourceAgent wysyłają komendy na
`agro/actuators/<id>/set` (każda z niepustym `reason`). Symulator i tak waliduje
każdą komendę samodzielnie — to ostatnia linia obrony przed błędnymi decyzjami
LLM lub agentów. Przy odrzuceniu ack ma `accepted: false` i kod z listy w
`contracts/api.md` (np. `invalid_json`, `duration_out_of_range`, `pump_off`,
`daily_limit_reached`, `device_fault`). Odrzucenia są logowane i wykorzystywane
w metrykach ewaluacji.

## Awaria LLM i fallback

Gdy model zawiedzie, system nie pozostaje bez planu: stosujemy reguły wariantu A.
Fallback włącza się, gdy:

- odpowiedzi nie da się sparsować do poprawnego JSON-a planu,
- API nie odpowie w ciągu 20 s (timeout),
- SafetyAgent dwa razy z rzędu zwróci `refuse` dla planu z LLM.

W `agro/log/decision` ustawiamy wtedy `fallback: true` (oraz `latency_ms` i liczbę
tokenów, jeśli są dostępne). Nawadnianie kontynuują reguły A; SafetyAgent
i symulator nadal filtrują komendy przed wykonaniem.
