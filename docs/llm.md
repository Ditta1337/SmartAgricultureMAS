# Rola LLM w fazie 4 (wariant B)

W fazie 4 porównujemy dwa warianty MAS na tym samym kontrakcie (`contracts/api.md`).
Różnica między dwoma wariantami dotyczy tylko `PlannerAgent`: w wariancie A decyzje
wynikają z reguł (progi, histereza, okno nocne), w B plan proponuje LLM.
Pozostali agenci działają bez zmian. LLM nie ma dostępu do aktuatorów:
polityka zwraca tylko treść planu, a Planner publikuje ją na `agro/plan`.
Komendy do zaworów i pompy wysyłają ValveAgent / ResourceAgent dopiero
po akceptacji planu.

## Co LLM proponuje

Planner zbiera snapshot kontekstu (stany stref, prognoza, woda, urządzenia),
historię z ostatnich 24 h oraz ewentualne notatki z `agro/event`. Do modelu trafia
prompt z rolą, politykami stref i schematem JSON. Oczekiwana odpowiedź to plan
w formacie tematu `agro/plan`, na przykład:

```json
{
  "plan_id": "p-B-120-1",
  "variant": "B",
  "created": "2027-07-02T06:00:00",
  "items": [
    { "zone": "Z3", "start": "2027-07-02T06:00:00", "duration_min": 25 }
  ],
  "rationale": "Z3 poniżej progu; nawadnianie nocą ze względu na wiatr w dzień"
}
```

`items` to lista dawek: strefa `Z1`…`Z4`, czas startu oraz `duration_min`
w zakresie 1…120. Pole `rationale` jest wymagane w B (w przeciwieństwie do A).
Temperaturę modelu ustawiamy na 0; odpowiedzi są cache’owane po hashu snapshotu,
żeby przy tym samym stanie uniknąć powtórnych wywołań i poprawić powtarzalność
przebiegów. Planner woła politykę co `planner.decision_every_ticks`
kroków z `agents/config.json` (domyślnie 4 = 1 h).

## Walidacja

Plan z LLM (tak samo jak plan z reguł) trafia do SafetyAgent. Agent sprawdza plan
**przed** jakąkolwiek komendą do aktuatorów:

- schemat planu (`plan_id`, `variant`, `created`, `items`) i w B niepuste `rationale`;
- strefy `Z1`…`Z4`, całkowite `duration_min` w zakresie 1…120, poprawny `start`
  (nie w przeszłości, najwyżej `safety.horizon_h` = 24 h naprzód), bez powtórzonej strefy;
- plan nie jest przeterminowany (`safety.max_plan_age_ticks`, domyślnie 4 kroki);
- najwyżej 2 otwarte zawory naraz, z uwzględnieniem dawek z wcześniej przyjętych planów;
- dość wody na czas pracy pompy, zbiornik powyżej `resource.min_tank_pct`, sprawna pompa i zawory;
- brak dawki w oknie `no_irrigation`.

Werdykt idzie na `agro/plan/verdict` (`accept` albo `refuse` z listą `reasons`).
Po akceptacji ValveAgent / ResourceAgent wysyłają komendy z niepustym `reason`.
Symulator i tak waliduje każdą komendę — to ostatnia linia obrony. Odrzucenia
są logowane i wykorzystywane w metrykach ewaluacji.

## Awaria LLM i fallback

Gdy model zawiedzie, system nie pozostaje bez planu: stosujemy reguły wariantu A.
Fallback włącza się, gdy:

- odpowiedzi nie da się sparsować do poprawnego JSON-a planu,
- API nie odpowie w ciągu 20 s (timeout),
- SafetyAgent dwa razy z rzędu zwróci `refuse` dla planu z LLM.

W `agro/log/decision` ustawiamy wtedy `fallback: true` (oraz `latency_ms` i liczbę
tokenów, jeśli są dostępne). Nawadnianie kontynuują reguły A; SafetyAgent
i symulator nadal filtrują komendy przed wykonaniem.
