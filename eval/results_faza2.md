# Wyniki fazy 2 — agent regułowy, 3 przebiegi

Scenariusz S1 (profil zakłóceń `low`), 2 dni symulacji (192 kroki po 15 min), seedy 1, 2, 3,
agent `agents/rule_agent.py` (domyślne parametry: zawór na 60 min, maks. 2 zawory naraz).

## Jak odtworzyć

```bash
docker compose up -d
for s in 1 2 3; do
  python agents/rule_agent.py &          # agent kończy się sam po {"event": "stop"}
  sleep 2
  python simulator/sim.py --seed $s --days 2 --tick-real-seconds 0.1 --run-id faza2_seed$s
  wait
done
python eval/summarize.py runs/faza2_seed*
```

## Metryki

- **M1** — zużycie wody: `water.used_total_m3` z ostatniego rekordu `state` / 2 ha [m³/ha]
- **M2** — % kroków (strefa × krok) z `theta_stress <= theta <= theta_fc`
- **M3** — liczba godzin (strefa × godzina) z `theta < theta_stress`
- **komendy / odrzucone** — rekordy `command` ogółem / z `accepted: false`

## Wyniki

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| faza2_seed1 | 1 | 102.00 | 100.00 | 0.00 | 70 | 0 |
| faza2_seed2 | 2 | 108.00 | 100.00 | 0.00 | 64 | 0 |
| faza2_seed3 | 3 | 99.75 | 100.00 | 0.00 | 54 | 0 |
| **średnia ± odch. std.** | | 103.25 ± 4.26 | 100.00 ± 0.00 | 0.00 ± 0.00 | 62.67 ± 8.08 | 0.00 ± 0.00 |

## Wnioski

- Wszystkie komendy agenta zostały przyjęte przez symulator (0 odrzuconych).
- Po otwarciu zaworu `theta` w strefie rośnie (np. Z3, seed 1: 14,02 → 14,33 p.p. w ok. 6 h
  nawadniania kroplowego), więc akcje agenta faktycznie zmieniają stan pola.
- W żadnym przebiegu wilgotność nie spadła poniżej `theta_stress` (M2 = 100 %, M3 = 0 h).
  Przy 2 dniach i niskich zakłóceniach to oczekiwane — różnice między wariantami pokażą
  dopiero dłuższe przebiegi i trudniejsze scenariusze (S2–S5).
- Do raportu końcowego potrzeba ≥ 5 przebiegów na wariant (tu 3 — wymóg fazy 2).
