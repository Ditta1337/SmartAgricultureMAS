# Wyniki fazy 3 — wariant A (MAS), 5 przebiegów na scenariusz

Scenariusze S1 (profil zakłóceń `low`), S4 (`medium`, limit 60 m³/dobę) i S5 (`high`),
2 dni symulacji (192 kroki po 15 min), seedy 1, 2, 3, 4, 5. Wariant A:
`agents/run_mas.py` (`planner.policy = rules`, kadencja 4 kroki). Punkt odniesienia:
agent `agents/rule_agent.py` (domyślne parametry: zawór na 60 min, maks. 2 zawory naraz)
oraz przebieg bez nawadniania. Metryki z logu prawdy `runs/<id>/events.jsonl`.
Symulator: `--tick-real-seconds 0 --sync`.

## Jak odtworzyć

```bash
docker compose up -d
python eval/run_eval.py --variants mas regulowy brak --scenarios S1 S4 S5 --days 2
python eval/summarize.py runs/eval_*_2d_seed*
```

## Metryki

- **M1** — zużycie wody: `water.used_total_m3` z ostatniego rekordu `state` / 2 ha [m³/ha]
- **M2** — % kroków (strefa × krok) z `theta_stress <= theta <= theta_fc`
- **M3** — liczba godzin (strefa × godzina) z `theta < theta_stress`
- **komendy / odrzucone** — rekordy `command` ogółem / z `accepted: false`

## Wyniki

### Wariant A, S1

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_mas_S1_2d_seed1 | 1 | 133.50 | 100.00 | 0.00 | 64 | 0 |
| eval_mas_S1_2d_seed2 | 2 | 97.50 | 100.00 | 0.00 | 63 | 0 |
| eval_mas_S1_2d_seed3 | 3 | 139.50 | 100.00 | 0.00 | 69 | 0 |
| eval_mas_S1_2d_seed4 | 4 | 96.75 | 100.00 | 0.00 | 60 | 0 |
| eval_mas_S1_2d_seed5 | 5 | 139.50 | 100.00 | 0.00 | 76 | 0 |
| **średnia ± odch. std.** | | 121.35 ± 22.25 | 100.00 ± 0.00 | 0.00 ± 0.00 | 66.40 ± 6.27 | 0.00 ± 0.00 |

### Wariant A, S4

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_mas_S4_2d_seed1 | 1 | 59.75 | 100.00 | 0.00 | 45 | 0 |
| eval_mas_S4_2d_seed2 | 2 | 57.30 | 100.00 | 0.00 | 38 | 1 |
| eval_mas_S4_2d_seed3 | 3 | 60.00 | 100.00 | 0.00 | 56 | 0 |
| eval_mas_S4_2d_seed4 | 4 | 59.45 | 100.00 | 0.00 | 46 | 0 |
| eval_mas_S4_2d_seed5 | 5 | 59.25 | 100.00 | 0.00 | 34 | 0 |
| **średnia ± odch. std.** | | 59.15 ± 1.07 | 100.00 ± 0.00 | 0.00 ± 0.00 | 43.80 ± 8.44 | 0.20 ± 0.45 |

### Wariant A, S5

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_mas_S5_2d_seed1 | 1 | 130.50 | 100.00 | 0.00 | 67 | 0 |
| eval_mas_S5_2d_seed2 | 2 | 111.00 | 100.00 | 0.00 | 71 | 3 |
| eval_mas_S5_2d_seed3 | 3 | 127.50 | 100.00 | 0.00 | 80 | 0 |
| eval_mas_S5_2d_seed4 | 4 | 121.50 | 100.00 | 0.00 | 68 | 0 |
| eval_mas_S5_2d_seed5 | 5 | 57.00 | 100.00 | 0.00 | 36 | 0 |
| **średnia ± odch. std.** | | 109.50 ± 30.28 | 100.00 ± 0.00 | 0.00 ± 0.00 | 64.40 ± 16.68 | 0.60 ± 1.34 |

### Agent z fazy 2, S1

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_regulowy_S1_2d_seed1 | 1 | 102.00 | 100.00 | 0.00 | 70 | 0 |
| eval_regulowy_S1_2d_seed2 | 2 | 108.00 | 100.00 | 0.00 | 64 | 0 |
| eval_regulowy_S1_2d_seed3 | 3 | 99.75 | 100.00 | 0.00 | 54 | 0 |
| eval_regulowy_S1_2d_seed4 | 4 | 102.00 | 100.00 | 0.00 | 65 | 0 |
| eval_regulowy_S1_2d_seed5 | 5 | 98.25 | 100.00 | 0.00 | 43 | 0 |
| **średnia ± odch. std.** | | 102.00 ± 3.71 | 100.00 ± 0.00 | 0.00 ± 0.00 | 59.20 ± 10.76 | 0.00 ± 0.00 |

### Agent z fazy 2, S4

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_regulowy_S4_2d_seed1 | 1 | 60.00 | 100.00 | 0.00 | 44 | 0 |
| eval_regulowy_S4_2d_seed2 | 2 | 60.00 | 100.00 | 0.00 | 44 | 3 |
| eval_regulowy_S4_2d_seed3 | 3 | 60.00 | 100.00 | 0.00 | 44 | 0 |
| eval_regulowy_S4_2d_seed4 | 4 | 60.00 | 100.00 | 0.00 | 38 | 0 |
| eval_regulowy_S4_2d_seed5 | 5 | 60.00 | 100.00 | 0.00 | 45 | 0 |
| **średnia ± odch. std.** | | 60.00 ± 0.00 | 100.00 ± 0.00 | 0.00 ± 0.00 | 43.00 ± 2.83 | 0.60 ± 1.34 |

### Agent z fazy 2, S5

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_regulowy_S5_2d_seed1 | 1 | 121.50 | 100.00 | 0.00 | 99 | 0 |
| eval_regulowy_S5_2d_seed2 | 2 | 136.50 | 100.00 | 0.00 | 103 | 4 |
| eval_regulowy_S5_2d_seed3 | 3 | 138.75 | 100.00 | 0.00 | 102 | 0 |
| eval_regulowy_S5_2d_seed4 | 4 | 140.25 | 100.00 | 0.00 | 107 | 0 |
| eval_regulowy_S5_2d_seed5 | 5 | 131.25 | 100.00 | 0.00 | 101 | 0 |
| **średnia ± odch. std.** | | 133.65 ± 7.60 | 100.00 ± 0.00 | 0.00 ± 0.00 | 102.40 ± 2.97 | 0.80 ± 1.79 |

### Bez nawadniania, S1

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_brak_S1_2d_seed1 | 1 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S1_2d_seed2 | 2 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S1_2d_seed3 | 3 | 0.00 | 97.40 | 5.00 | 0 | 0 |
| eval_brak_S1_2d_seed4 | 4 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S1_2d_seed5 | 5 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| **średnia ± odch. std.** | | 0.00 ± 0.00 | 99.48 ± 1.16 | 1.00 ± 2.24 | 0.00 ± 0.00 | 0.00 ± 0.00 |

### Bez nawadniania, S4

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_brak_S4_2d_seed1 | 1 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S4_2d_seed2 | 2 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S4_2d_seed3 | 3 | 0.00 | 97.40 | 5.00 | 0 | 0 |
| eval_brak_S4_2d_seed4 | 4 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S4_2d_seed5 | 5 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| **średnia ± odch. std.** | | 0.00 ± 0.00 | 99.48 ± 1.16 | 1.00 ± 2.24 | 0.00 ± 0.00 | 0.00 ± 0.00 |

### Bez nawadniania, S5

| przebieg | seed | M1_m3_ha | M2_pct | M3_h | komendy | odrzucone |
| --- | --- | --- | --- | --- | --- | --- |
| eval_brak_S5_2d_seed1 | 1 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S5_2d_seed2 | 2 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S5_2d_seed3 | 3 | 0.00 | 97.40 | 5.00 | 0 | 0 |
| eval_brak_S5_2d_seed4 | 4 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| eval_brak_S5_2d_seed5 | 5 | 0.00 | 100.00 | 0.00 | 0 | 0 |
| **średnia ± odch. std.** | | 0.00 ± 0.00 | 99.48 ± 1.16 | 1.00 ± 2.24 | 0.00 ± 0.00 | 0.00 ± 0.00 |

## Wnioski

- Wariant A i agent z fazy 2 utrzymały wilgotność w pasie (`M2 = 100 %`, `M3 = 0 h`)
  na S1, S4 i S5. Bez nawadniania seed 3 schodzi poniżej `theta_stress` (M3 = 5 h).
- Odrzucenia to wyłącznie `device_error` (losowa awaria komendy zaworu): 1 w S4
  i 3 w S5 u wariantu A. Agenci nie ponawiają w kółko tej samej błędnej komendy.
- W S4 oba warianty z agentami zatrzymują się na limicie ok. 60 m³/ha, bo limit dobowy
  to 60 m³ na 2 ha. Wariant A zużywa średnio 59,15 ± 1,07 m³/ha.
- W S5 wariant A zużywa mniej wody niż agent z fazy 2 (109,50 vs 133,65 m³/ha), ale
  rozrzut jest duży: seed 5 kończy na 57 m³/ha. Przy profilu `high` decyzje są bardziej
  zależne od seeda.
- Przy 2 dniach nie włączają się jeszcze zaplanowane awarie: pompa w S4 (dzień 6),
  okno oprysku w S4 (dzień 8) i zawieszony czujnik Z3 w S5 (dzień 4). Słabe miejsca
  wariantu A przy dłuższych przebiegach (upał S3, racjonowanie S4, dryft Z2,
  zero-jedynkowa reguła deszczu) są opisane w `docs/mas.md`.
