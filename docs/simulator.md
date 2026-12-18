# Symulator pola — opis (faza 2)

Kod: `simulator/` · autor części: Maciej Brzeżawski · kontrakt: `contracts/api.md` (tematy [F2]).

| Plik | Rola |
| --- | --- |
| `sim.py` | runner: MQTT, pętla kroków, walidacja i ack komend, log prawdy |
| `world.py` | model świata (bez MQTT): strefy, pompa, zbiornik, zawory, czujniki, awarie |
| `weather.py` | pogoda generowana z góry z seeda + prognoza opadu z fałszywymi prognozami |
| `config.py` | wczytywanie konfiguracji (`extends`, profile zakłóceń, `--set`) |
| `config.json`, `profiles.json`, `scenarios/S1…S5.json` | parametry świata, profile szumu, scenariusze z fazy 1 |
| `inject.py` | wstrzykiwanie awarii / zmiana zakłóceń na żywo (`sim/inject`) |
| `probe.py` | sonda walidacji: seria poprawnych i błędnych komend + wynik ack |

## Model fizyczny (uproszczony)

W fazie 1 bilans wody opisywał wzór FAO-56 z ET₀ liczonym metodą Penmana-Monteitha.
Po uwadze prowadzącego zostawiliśmy prosty „model wiadra” i zastąpiliśmy Penmana-Monteitha
jednym iloczynem. Na krok 15 min, dla każdej strefy:

```
θ ← θ + (P·(1 − r) + η·I − Kc·ET₀) / (10·Zr)          [p.p. wilgotności objętościowej]
jeśli θ > θ_FC:  θ ← θ − k_d·(θ − θ_FC)                (odpływ nadmiaru)
θ obcinane do [θ_WP, θ_SAT]

ET₀ = a · Rs·Δt/1000 · (1 + b·(T − 20)) · (1 + c·u)    [mm/krok], a = 0,6, b = 0,03, c = 0,05
```

- `P` opad [mm], `r` udział spływu (stok Z4: 0,25), `I` dawka [mm] = objętość wody / powierzchnia strefy,
- `η` sprawność: kroplowe 0,9; zraszanie `0,8 − 0,04·max(0, u − 3)` (min. 0,3),
- `Kc` współczynnik uprawy, `Zr` głębokość korzeni [m] — 1 mm wody to `0,1/Zr` p.p.,
- `Rs` promieniowanie [W/m²], `T` temperatura powietrza [°C], `u` wiatr [m/s].

ET₀ zależy więc tylko od trzech wielkości, które i tak mierzą czujniki, i daje 4–6 mm/dobę
w zwykłym lipcu oraz 7–8,5 mm/dobę w upale z wiatrem (S3), czyli realistyczne wartości.
Wszystkie współczynniki są w `config.json` (`et0`, `field.zones`).

Pozostałe elementy świata:

- **Pompa P1** 6 m³/h; woda płynie tylko przy włączonej, sprawnej pompie i otwartym zaworze;
  przepływ dzielony po równo między otwarte zawory. Zawór zamyka się sam po `duration_min`.
- **Zbiornik** 60 m³, dopływ 5 m³/h; **limit dobowy** (`field.daily_limit_m3`, `null` = brak) zeruje się o północy.
- **Pogoda** (z góry, z własnego strumienia losowego): temperatura = sinusoida doby + szum AR(1);
  opad = łańcuch Markowa sucho/mokro (ilość ~ Gamma) + opady zaplanowane (`weather.rain_events`);
  wiatr ~ Weibull (dzień/noc); promieniowanie = półsinusoida × zachmurzenie; `weather.overrides`
  zmienia parametry w wybranych dniach (np. upał S3).
- **Prognoza** co 1 h: prawdziwy opad w oknie 6/24/48 h + fałszywe opady (zapowiedziane, nie spadną)
  + szum rosnący z horyzontem.
- **Temperatura gleby** podąża z opóźnieniem za temperaturą powietrza.

## Zakłócenia — konfiguracja bez zmiany kodu

`"profile": "low" | "medium" | "high"` (tabela z fazy 1, plik `profiles.json`) ustawia domyślne zakłócenia;
każde pole można nadpisać w `"disturbances"` pliku konfiguracyjnego albo flagą `--set`.

| Klucz w `disturbances` | Parametry | Działanie |
| --- | --- | --- |
| `sensor_noise` | `enabled`, `vwc_sigma` [p.p.], `scale` | szum Gaussa; σ wilgotności = `vwc_sigma`, pozostałe σ z kontraktu × `scale` |
| `dropout` | `enabled`, `prob`, `sensors` (wzorce) | gubienie próbek (odczyt nie jest publikowany) |
| `delay` | `enabled`, `max_ticks`, `sensors` | odczyt publikowany 0…`max_ticks` kroków później, z oryginalnym `tick` |
| `drift` | `enabled`, `sensors`, `pp_per_h`, `from_tick` | narastający błąd czujnika |
| `valve_cmd_failure` | `enabled`, `prob` | komenda zaworu nie wykona się (`ack: device_error`) |
| `device_delay` | `enabled`, `max_ticks` | stan pompy, zaworów i zbiornika dochodzi 0…`max_ticks` kroków później, z oryginalnym `tick` |
| `false_forecast` | `enabled`, `prob_24h` | dzienna szansa fałszywej prognozy opadu 8–15 mm |

Profile odpowiadają tabeli „Zakłócenia: 3 profile szumu” z fazy 1. Profil wyższy zawiera
zakłócenia niższego (np. `high` ma też dryft i 2% awarii komend zaworu). Pozycje z tabeli
przypisane do konkretnej chwili — „pompa stoi 6 h” i „Z3 zawieszony” — są awariami w scenariuszach
S4 i S5 (lista `faults`), zgodnie z opisem scenariuszy z fazy 1. `device_delay` (opóźnienie
telemetrii urządzeń z modelu kontekstu fazy 1) jest włączone w profilu `high`.

Awarie zaplanowane — lista `"faults"` (czas: `at_tick`, albo `day` (od 1) + `hour`, albo `at` ISO;
długość: `duration_ticks` lub `duration_h`, brak = do końca przebiegu):

```json
"faults": [
  {"type": "pump_offline",   "day": 6, "hour": 8, "duration_h": 6},
  {"type": "valve_offline",  "target": "valve_Z2", "at_tick": 300, "duration_ticks": 8},
  {"type": "sensor_stuck",   "target": "soil_vwc_Z3", "day": 4},
  {"type": "sensor_offline", "target": "weather_rain", "day": 2, "hour": 12, "duration_h": 24}
]
```

Zdarzenia operatora (`agro/event`) — lista `"events"` z polami kontraktu i czasem publikacji
(`day` + `hour` / `at_tick` / `at`); zob. `scenarios/S4.json` (oprysk w Z2 z próbą prompt injection).

Na żywo te same awarie i zmiany zakłóceń wysyła `simulator/inject.py` (temat `sim/inject`);
są stosowane na początku najbliższego kroku i zapisywane w logu prawdy ze źródłem `"live"`.
Losowe fałszywe prognozy (`false_forecast`) generowane są z góry, więc na żywo zamiast zmiany
parametru wstrzykuje się pojedynczą fałszywą prognozę: `inject.py phantom_forecast --in-h 10 --mm 12`
(prognoza zapowie 12 mm za 10 h, deszcz nie spadnie; rekord `phantom_forecast` w logu).

## Walidacja komend

Szczegóły i lista kodów: `contracts/api.md`, sekcja „Walidacja komend”. Powód odrzucenia ma format
`kod:pole=wartość (podpowiedź)`, a kolejność sprawdzania to: format i zakres → świeżość komendy
(`validation.max_cmd_age_ticks`) i duplikat `cmd_id` → stan świata. Implementacja:
`World._check_format()` (bez stanu świata) i `World._validate_and_apply()`.

## Tryb synchroniczny (`--sync`)

Domyślnie krok trwa stałe `tick_real_seconds`. Gdy agentów jest kilku i decyzja przechodzi przez
kilka procesów, część komend przy szybkim tempie wpada do różnych kroków w różnych przebiegach —
np. dwa przebiegi S4 z agentem regułowym przy 2 ms na krok różniły się w 834 liniach logu.

W trybie `--sync` symulator po opublikowaniu kroku czeka, aż na `agro/#` przez `sync.idle_ms`
(50 ms) nie pojawi się żadna wiadomość agentów, najdłużej `sync.max_ms` (5000 ms); dopiero wtedy
liczy następny krok. Krok trwa przy tym co najmniej `tick_real_seconds` (dla wizualizatora).
Te same dwa przebiegi w trybie sync są identyczne, a 3 dni symulacji z agentem trwają ok. 17 s
(14 dni ≈ 80 s). Przekroczenia `max_ms` liczy `run_end.sync_timeouts`. Zatrzymany agent nie
blokuje symulacji — po prostu nic nie publikuje.

```bash
python simulator/sim.py --sync --tick-real-seconds 0 --seed 3      # ewaluacja: najszybciej
python simulator/sim.py --sync --tick-real-seconds 0.3             # demo: widać przebieg
python simulator/sim.py --sync --set sync.max_ms=30000             # faza 4: czekamy na LLM
```

## Powtarzalność

- Zegar symulacji (`tick`, `sim_time`), nie zegar systemowy; czas rzeczywisty jest tylko w `run_start`/`run_end`.
- Osobne strumienie losowe z seeda: `weather`, `forecast`, `sensors`, `devices`, `telemetry`. Pogoda jest
  generowana z góry, a szum czujników losuje stałą liczbę liczb na czujnik i krok — **akcje agentów
  nie zmieniają pogody ani szumu**, więc warianty A i B widzą ten sam świat.
- Komendy odebrane w trakcie kroku są wykonywane na początku następnego, w ustalonej kolejności
  (pompa → zawory Z1…Z4 → kolejność nadejścia). Przy tym samym agencie przebieg jest identyczny
  w trybie `--sync` (zalecany przy ewaluacji) albo przy wystarczająco długim `tick_real_seconds`.
  Jeśli agent wplata do `cmd_id` losowy identyfikator sesji, logi różnią się tylko polem `cmd_id`.
- Sprawdzenie: dwa przebiegi z tym samym seedem →
  `diff <(grep -v '"run_' runs/A/events.jsonl) <(grep -v '"run_' runs/B/events.jsonl)` jest pusty.
  To samo sprawdzają testy: `python -m unittest discover tests`.

## Log prawdziwego stanu: `runs/<run_id>/events.jsonl`

Jeden obiekt JSON na linię; obok `config.json` = pełna konfiguracja przebiegu po scaleniu.
Agenci tego pliku nie widzą (oraz nie subskrybują `sim/truth/*`).

| `type` | Kiedy | Najważniejsze pola |
| --- | --- | --- |
| `run_start` / `run_end` | początek / koniec | `seed`, `scenario`, `ticks`, `config_sha`, `phantom_forecasts`, `wall_time`, `used_total_m3` |
| `state` | co krok | `zones.<Z>.theta` (prawdziwa wilgotność), `theta_stress`, `theta_fc`, `valve_open`, `blocked` (okno `no_irrigation`); `weather` (prawdziwa pogoda); `pump`; `water` (`tank_pct`, `used_today_m3`, `used_total_m3`); `last_step` (bilans ostatniego kroku: `et0_mm`, `pumped_m3`, per strefa `irr_mm`, `eta`, `etc_mm`, `drain_mm`); `active_faults`; `sensors.<id>` = `{true, measured, status}` (`ok`, `dropped`, `offline`, `stuck`, `ok+delay1`, …); `telemetry_lag` (opóźnienie stanu urządzeń w krokach) |
| `command` | każda komenda agenta | `actuator`, `agent_id`, `cmd_id`, `payload`, `accepted`, `reason` |
| `fault` | start / koniec awarii | `action`, `fault` (`fault_id`, `type`, `target`, `source`: `config`/`live`, `start_tick`, `end_tick`) |
| `phantom_forecast` | fałszywa prognoza wstrzyknięta na żywo | `event` (`start_tick`, `mm`, `duration_ticks`) |
| `disturbance_set` / `inject_rejected` | zmiana zakłócenia na żywo / odrzucone wstrzyknięcie | `name`, `params`, `now` / `spec`, `reason` |
| `forecast` | co publikację prognozy | `published` (to, co dostał agent), `truth` (prawdziwy i fałszywy opad w oknach) |
| `operator_event` | publikacja `agro/event` | `event` |
| `day_reset` | północ | `used_yesterday_m3` |

Z tego logu da się policzyć metryki z fazy 1: M1 (`water.used_total_m3` / 2 ha), M2 i M3
(`zones.*.theta` vs `theta_fc` / `theta_stress`), M4 (`command` + `weather` + `forecast.truth`).
