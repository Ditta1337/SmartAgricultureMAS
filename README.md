# Smart Agriculture MAS

Kontekstowe, predykcyjne nawadnianie 4 stref pola (2 ha): klasyczny MAS (A) kontra MAS z LLM (B)
— te same czujniki, te same akcje, ten sam symulator. Broker MQTT + symulator + agenci jako
osobne procesy + logi do ewaluacji.

## Struktura

```
docker-compose.yml          broker MQTT (Mosquitto)
contracts/api.md            kontrakt API: tematy MQTT, formaty JSON i protokół agentów ([F2], [F3])
CHANGELOG.md                zmiany kontraktu od tagu faza-1
simulator/sim.py            symulator: MQTT, walidacja komend, log prawdziwego stanu
simulator/world.py          model świata: bilans wody stref, pompa, zbiornik, zawory, czujniki, awarie
simulator/weather.py        pogoda i prognoza opadu (z seeda, niezależne od akcji agentów)
simulator/config.json       parametry bazowe (seed, długość, pole, pogoda, zakłócenia)
simulator/profiles.json     profile zakłóceń low / medium / high (tabela z fazy 1)
simulator/scenarios/        scenariusze S1–S5 z fazy 1
simulator/inject.py         awarie i zmiana zakłóceń na żywo
simulator/probe.py          sonda walidacji komend (poprawne i błędne komendy -> ack)
visualizer/                 wizualizator MQTT (TypeScript, Vite)
tests/                      testy symulatora i agentów (bez brokera)
docs/simulator.md           model, konfiguracja zakłóceń, format logu prawdy
agents/                     wariant A: agenci (osobne procesy), config.json, policies/, run_mas.py
agents/rule_agent.py        prosty agent z fazy 2 (punkt odniesienia)
docs/mas.md                 wariant A: agenci, protokół, koordynacja, reguły, odstępstwa od fazy 1
eval/run_eval.py            cała ewaluacja jedną komendą (warianty × scenariusze × seedy)
eval/summarize.py           metryki z wielu przebiegów
runs/                       wyniki przebiegów (nie commitujemy)
```



## Uruchomienie od zera

Wymagania: Python 3.10+, Docker (albo dowolny broker MQTT na `localhost:1883`).

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
docker compose up -d                                  # broker MQTT

python simulator/sim.py --seed 1                      # scenariusz S1, 14 dni, 0,5 s na krok
```

Wynik przebiegu: `runs/<scenariusz>_seed<N>_<data>/events.jsonl` (log prawdziwego stanu)
i `config.json` (pełna konfiguracja przebiegu). Własna nazwa: `--run-id seed1`.

### Wariant A — klasyczny MAS (faza 3)

12 agentów, każdy jako osobny proces z własnym klientem MQTT: SensorAgent ×4, PlannerAgent,
SafetyAgent, ResourceAgent, ValveAgent ×4, LoggerAgent. Opis ról, protokołu i koordynacji:
[`docs/mas.md`](docs/mas.md). Od zera (broker z `docker compose up -d`, aktywne `.venv`):

```bash
python agents/run_mas.py --sim -- --config simulator/scenarios/S4.json --seed 1 --days 3 --tick-real-seconds 0.1
```

`run_mas.py` uruchamia agentów, po 2 s symulator z argumentami podanymi po `--` i kończy się
razem z przebiegiem. Na starcie wypisuje PID każdego agenta. `--quiet` pokazuje tylko decyzje
i ostrzeżenia, `--skip <agent_id>` pomija wybranego agenta. Agentów można też uruchomić bez
symulatora (`python agents/run_mas.py`) i symulator w drugim terminalu.

- **Scenariusz i seed:** argumenty symulatora po `--` (`--config simulator/scenarios/S1…S5.json`, `--seed N`, `--days N`).
- **Powtarzalny i szybki przebieg:** `--sync --tick-real-seconds 0` po `--` (symulator robi następny krok,
  gdy agenci skończą; ten sam seed daje ten sam log prawdy, 3 doby w ok. 20 s).
- **Kadencja decyzji:** `planner.decision_every_ticks` w `agents/config.json` (domyślnie 4 kroki = 1 h;
  ta sama wartość obowiązuje w fazie 4). Bez edycji pliku: `python agents/run_mas.py --set planner.decision_every_ticks=1 --sim -- ...`.
- **Moduł decyzyjny:** `planner.policy` (`rules`; w fazie 4 `llm`), reguły w `agents/policies/rules.py`.
- **Wyniki:** log prawdy `runs/<run_id>/events.jsonl`, rozmowy agentów `runs/<run_id>/agents.jsonl`,
  podsumowanie komunikacji `runs/<run_id>/agents_summary.json`.
- **Demo awarii agenta:** `kill <PID>` jednego agenta w trakcie przebiegu. Reszta działa dalej, a na
  `agro/notify` pojawia się ostrzeżenie (np. „brak stanu strefy Z3”, „valve_Z1 nie odpowiada”).

### Agent regułowy (faza 2)

Prosty agent nawadniania `agents/rule_agent.py` zna świat tylko z `agro/#`. Gdy wygładzona
wilgotność strefy spadnie poniżej progu START, włącza `pump_P1` i otwiera `valve_<zone>` na 60 min.
Otwarcie ponawia, dopóki strefa nie osiągnie progu STOP. Naraz otwiera maks. 2 zawory.
Respektuje awarie pompy i zaworów, brak wody, limit dobowy i okna `no_irrigation` z `agro/event`.
Kończy pracę po `agro/control` `stop`. Uruchom go w osobnym terminalu **przed** symulatorem:

```bash
python agents/rule_agent.py                          # opcje: --duration 30 --max-open 1 --zones Z1,Z3
python simulator/sim.py --seed 1 --days 2 --tick-real-seconds 0.1
```

W logu prawdy (`runs/<run_id>/events.jsonl`) komendy agenta to rekordy `command` z `accepted: true`.

Ograniczenie: agent ufa czujnikom. W profilach `medium` i `high` czujnik `soil_vwc_Z2` ma dryft
i zawyża odczyt, więc agent nie podlewa Z2, chociaż prawdziwa wilgotność spada poniżej progu
stresu (np. w S4). Tak samo zawieszony czujnik Z3 w S5 go myli. Zostawiamy to celowo jako punkt
odniesienia dla wariantu z LLM.

Podgląd tego, co widzą agenci (opcjonalnie, jeśli macie klienta Mosquitto):
`mosquitto_sub -t 'agro/#' -v`.

### Wizualizator na żywo

Uruchom broker przez `docker compose up -d`. W osobnym terminalu z katalogu projektu
(Node.js 22.12+ i npm) uruchom stronę przed symulatorem, żeby widzieć przebieg od pierwszego kroku.

```bash
cd visualizer
npm ci
npm run dev
```

Otwórz adres podany przez Vite i uruchom `python simulator/sim.py --seed 1` w terminalu z aktywnym
środowiskiem Pythona w katalogu projektu. Symulator i agenci używają portu 1883 tego samego
brokera, z którym strona łączy się przez MQTT po WebSocket na porcie 19001.

- **Inject valve fault** wyłącza zawór wybranej strefy (Z1–Z4) na 8 kroków. Obserwuj zdarzenia i stan zaworu.
- Pasek pogody: temperatura, opad, wiatr, wilgotność i prognoza na 6 / 24 / 48 h.
- Wykres porównuje wilgotność gleby i pomiar czujnika z `sim/truth/state`. Linie **Stress** i **Field capacity** to progi strefy.
- Karta strefy: próg stresu / pojemność polowa i zapas do stresu.
- W **Commands** sprawdź uzasadnienie, wynik walidacji i `cmd_id` z `sim/truth/event`.
  Po otwarciu zaworu przejdź o krok dalej. **Water, last tick** pokazuje dawkę z zakończonego kroku.
- **Agent messages** pokazuje wiadomości agentów na żywo. Porównaj `plan_id` planu i werdyktu.
  Karta strefy pokazuje wynik SensorAgent tylko dla wybranego kroku. Agent z fazy 2 nie publikuje tych danych.
- **All events** pokazuje też zmiany zakłóceń i fałszywą prognozę dodaną podczas symulacji.
  Wpis `run_end` podaje zużycie wody po ostatnim kroku.
- Kliknij zdarzenie lub przesuń suwak, żeby sprawdzić stan w danym kroku. **Go live** wraca do bieżącego kroku.
- Historia na żywo obejmuje dane odebrane od otwarcia strony. **Open saved run** wczytuje
lokalnie `runs/<run_id>/events.jsonl` i odłącza MQTT. Log symulatora pomija wiadomości agentów. **Reconnect live** otwiera ponownie widok na żywo.



### Symulator — seed, scenariusz, parametry

```bash
python simulator/sim.py --seed 7                                     # inny seed
python simulator/sim.py --config simulator/scenarios/S5.json --seed 3 # scenariusz z fazy 1 (S1–S5)
python simulator/sim.py --days 2 --tick-real-seconds 0.1             # krótszy / szybszy przebieg
python simulator/sim.py --set disturbances.dropout.prob=0.2 \
                        --set disturbances.delay.enabled=true        # dowolny parametr z configu
python simulator/sim.py --offline --tick-real-seconds 0              # bez brokera (sam model)
python simulator/sim.py --sync --tick-real-seconds 0 --seed 3        # z agentami: krok, gdy agenci skończą
```

**Tryb** `--sync` **zalecamy przy ewaluacji z agentami:** symulator przechodzi do następnego kroku
dopiero, gdy agenci przestaną publikować (cisza na `agro/#` przez 50 ms, najdłużej 5 s).
Przebieg jest wtedy powtarzalny także przy kilku procesach agentów i trwa tyle, ile agenci
potrzebują (14 dni z agentem ≈ 80 s). Na demo: `--sync --tick-real-seconds 0.3`.

Zakłócenia zmienia się **w pliku konfiguracyjnym, bez zmiany kodu** — `simulator/config.json`
(domyślny) albo plik scenariusza `simulator/scenarios/S1…S5.json` (dziedziczy po `config.json`
i nadpisuje wybrane pola; wybór flagą `--config`). Klucze: `"profile"` (`low`/`medium`/`high`,
wartości profili w `simulator/profiles.json`),
sekcja `"disturbances"` (szum, gubienie próbek, opóźnienie odczytów, dryft, awarie komend zaworu,
opóźnienie telemetrii urządzeń, fałszywe prognozy) i lista `"faults"` (awaria pompy/zaworu, zawieszony lub wyłączony czujnik
o zadanej porze i długości). Pełny opis: `[docs/simulator.md](docs/simulator.md)`.

### Zakłócenie na żywo (demo)

Przy działającym symulatorze, w drugim terminalu (każdy nowy terminal: najpierw aktywacja `.venv`):

```bash
source .venv/bin/activate                                    # Windows: .venv\Scripts\activate
python simulator/inject.py pump_offline --duration-h 6       # pompa stoi 6 h (24 kroki)
python simulator/inject.py valve_offline --target valve_Z2   # awaria zaworu Z2
python simulator/inject.py sensor_stuck --target soil_vwc_Z3 # zawieszony czujnik
python simulator/inject.py noise --sigma 4 --scale 3         # szum jak w profilu high
python simulator/inject.py set dropout prob=0.3              # gubienie 30% próbek
python simulator/inject.py phantom_forecast --in-h 10 --mm 12 # fałszywa prognoza: 12 mm za 10 h
python simulator/inject.py set device_delay enabled=true max_ticks=2  # opóźniony stan urządzeń
python simulator/inject.py clear                             # usuń wszystkie awarie
python simulator/inject.py pause   /   resume   /   speed 0.1
```

Każde wstrzyknięcie jest potwierdzane (`sim/inject/ack`) i trafia do logu prawdy.
Awaria urządzenia jest widoczna dla agentów w `agro/device/.../state` (`"fault": "offline"`)
i w odrzuceniach komend; awarie czujników widać tylko po danych.

### Powtarzalność

Ten sam seed i ta sama konfiguracja dają identyczny log prawdy (poza `wall_time` w `run_start`/`run_end`):

```bash
python simulator/sim.py --offline --tick-real-seconds 0 --seed 4 --run-id a
python simulator/sim.py --offline --tick-real-seconds 0 --seed 4 --run-id b
diff <(grep -v '"run_' runs/a/events.jsonl) <(grep -v '"run_' runs/b/events.jsonl) && echo identyczne
```



### Walidacja komend i testy

```bash
python simulator/probe.py                # przy działającym symulatorze: 16 komend, oczekiwane ack
python -m unittest discover tests        # testy modelu, walidacji, awarii i powtarzalności
```



### Ewaluacja

```bash
docker compose up -d
python eval/run_eval.py                                      # warianty mas, regulowy, brak × S1–S5 × 5 seedów × 14 dni
python eval/run_eval.py --variants mas regulowy brak --scenarios S1 S4 S5 --days 2  # siatka fazy 3
python eval/run_eval.py --variants mas regulowy              # wariant A i punkt odniesienia z fazy 2
python eval/run_eval.py --scenarios S1 S4 S5                 # wybrane scenariusze (w tym trudne S4 i S5)
python eval/run_eval.py --scenarios S4 --seeds 1 2 --days 2  # szybka próba
python eval/summarize.py runs/eval_*                         # same tabele z istniejących logów
```

Skrypt sam uruchamia agentów i symulator (`--sync`) i wypisuje tabele w Markdown: średnia ± odch. std.
dla każdego wariantu i scenariusza oraz pojedyncze przebiegi. W tym czasie nie uruchamiaj innych
agentów ani symulatorów — korzystają z tego samego brokera. Warianty: `mas` (klasyczny MAS, faza 3),
`regulowy` (agent z fazy 2) i `brak` (punkt odniesienia bez nawadniania). Wyniki fazy 2 są w
`eval/results_faza2.md`. Wyniki fazy 3 zapisujemy w `eval/results_faza3.md`.

## Zasady, których się trzymamy przez cały projekt

1. **Rozproszenie:** każdy agent to osobny proces; komunikacja tylko przez broker.
2. **Kontrakt:** oba warianty MAS (klasyczny i z LLM) używają tego samego `contracts/api.md`
  – tych samych czujników i tych samych akcji.
3. **Powtarzalność:** seed ustala losową część świata (pogoda, prognoza, szum, awarie).
  Czas reakcji agentów przez sieć może się różnić między przebiegami – dlatego wyniki
   podajemy jako średnią i rozrzut z co najmniej 5 przebiegów.
4. **Logi:** wszystko, co będzie potrzebne do ewaluacji, trafia do `runs/<run_id>/events.jsonl`.
  W wariancie z LLM logujcie dodatkowo prompt, odpowiedź, liczbę tokenów i czas odpowiedzi.
5. **Sekrety:** klucze API tylko w `.env` (wzór w `.env.example`), nigdy w repozytorium.
6. **Dane:** wyłącznie syntetyczne, bez prawdziwych danych osobowych.
7. **Wersje:** po każdej fazie tag w repozytorium: `faza-1`, `faza-2`, ... `faza-5`.



## Wykorzystanie AI

- Maciej Mężyk (wizualizator) — OpenAI Codex (Astra), w fazie 3 także Claude Code. Faza 2: generowanie kodu strony i połączenia z MQTT. Faza 3: generowanie kodu widoku decyzji agentów (`visualizer/`). Kod przejrzałem i sprawdziłem na przebiegach z agentami.
- Artur Dwornik (agent regułowy w fazie 2, wariant A w fazie 3) — Claude Code (Claude Opus 5.5).
  Faza 2: zaproponowanie reguł agenta nawadniania. Faza 3: generowanie kodu agentów (`agents/`), Kod, wyniki i dokumentację przejrzałem i sprawdziłem na przebiegach.
- Michał Dydek (ewaluacja) — Claude Code (Claude Opus 5.5). Generowanie kodu skryptów ewaluacji (`run_eval.py`, `summarize.py`) i testów.
- Maciej Brzeżawski (symulator) — Cursor (agent AI, Claude Opus 5.5). Generowanie kodu symulatora i testów, uproszczenie wzoru ET₀, walidacja komend, tryb synchroniczny i dokumentacja symulatora. Kod przejrzany, uruchomiony i przetestowany przez autora.
- Iwo Szczepaniak — Cursor. Faza 2: szkic `docs/llm.md`. Faza 3: w wizualizatorze pogoda, stres gleby i awaria zaworu Z1–Z4; wariant `mas` w `eval/run_eval.py`. 
Każdą zmianę napisaną przez agenta zreviewowałem, uruchomiłem i przetestowałem.
## Wkład indywidualny


| Osoba             | Za co odpowiadała                                                                                                                                                   | Najważniejsze pliki / commity                                                                                             |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Maciej Brzeżawski | symulator pola: model wody i pogody, zakłócenia i awarie (konfiguracja i na żywo), walidacja komend, log prawdy, tryb synchroniczny; kontrakt po stronie symulatora | `simulator/`, `tests/test_simulator.py`, `docs/simulator.md`, `CHANGELOG.md`; commit `3e03ab9` (faza 2) i poprawki fazy 3 |
| Michał Dydek | ewaluacja: metryki M1–M3 i powody odrzuceń z logu prawdy, uruchamianie całej ewaluacji jedną komendą (warianty × scenariusze × seedy), punkt odniesienia bez nawadniania, wyniki fazy 2 | `eval/`, `tests/test_eval.py`; commit `a6cc208` (faza 2) i ewaluacja fazy 3 |
| Artur Dwornik | wariant A: agenci z fazy 1 jako osobne procesy, protokół i koordynacja, SafetyAgent, moduł decyzyjny `policy: rules`, kadencja w konfiguracji | `agents/`, `tests/test_mas.py`, `tests/mas_harness.py`, `docs/mas.md`, `contracts/api.md` (protokół agentów), `CHANGELOG.md` |
| Maciej Mężyk | wizualizator MQTT, wykres i historia, wstrzykiwanie awarii zaworu, widok decyzji agentów i dawek wody | `visualizer/`, commit `0fa7f05` i zmiany w `visualizer/` w fazie 3 |
| Iwo Szczepaniak | `docs/llm.md` jako specyfikacja fazy 4; w wizualizatorze pogoda, stres gleby i awaria zaworu Z1–Z4; wariant `mas` w ewaluacji | `docs/llm.md`, `visualizer/`, `eval/run_eval.py` |
