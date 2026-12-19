# Smart Agriculture MAS

Kontekstowe, predykcyjne nawadnianie 4 stref pola (2 ha): klasyczny MAS (A) kontra MAS z LLM (B)
— te same czujniki, te same akcje, ten sam symulator. Broker MQTT + symulator + agenci jako
osobne procesy + logi do ewaluacji.

## Struktura

```
docker-compose.yml          broker MQTT (Mosquitto)
contracts/api.md            kontrakt API: tematy MQTT i formaty JSON ([F2] = działa w fazie 2)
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
tests/                      testy symulatora (bez brokera)
docs/simulator.md           model, konfiguracja zakłóceń, format logu prawdy
agents/                     agenci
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

- **Inject Z1 valve fault** wyłącza zawór Z1 na 8 kroków. Obserwuj zdarzenia i stan zaworu.
- Wykres porównuje wilgotność gleby i pomiar czujnika z `sim/truth/state`.
Lista zdarzeń pokazuje m.in. komendy i wynik ich walidacji z `sim/truth/event`.
- Kliknij zdarzenie lub przesuń suwak, żeby sprawdzić stan w danym kroku. **Go live** wraca do bieżącego kroku.
- Historia na żywo obejmuje dane odebrane od otwarcia strony. **Open saved run** wczytuje
lokalnie `runs/<run_id>/events.jsonl` i odłącza MQTT. **Reconnect live** otwiera ponownie widok na żywo.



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
python eval/run_eval.py                                      # wszystkie scenariusze (S1–S5) × 5 seedów × 14 dni
python eval/run_eval.py --scenarios S1 S2 S3                 # tylko wybrane scenariusze
python eval/run_eval.py --scenarios S4 --seeds 1 2 --days 2  # szybka próba
python eval/summarize.py runs/eval_*                         # same tabele z istniejących logów
```

Skrypt sam uruchamia agentów i symulator (`--sync`) i wypisuje tabele w Markdown: średnia ± odch. std.
dla każdego wariantu i scenariusza oraz pojedyncze przebiegi. W tym czasie nie uruchamiaj innych
agentów ani symulatorów — korzystają z tego samego brokera. Warianty: `brak` (punkt odniesienia bez
nawadniania) i `regulowy` (agent z fazy 2); nowe dopisuje się w `VARIANTS` w `eval/run_eval.py`.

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

- Maciej Mężyk (wizualizator) — OpenAI Codex (m.in. Astra 6.2). Analiza wymagań, generowanie kodu interfejsu, konfiguracja WebSocket i testy integracji MQTT.
- Artur Dwornik (agent regułowy) — Claude Code (Claude Opus 5.5). Zaproponowanie reguł agenta nawadniania.
- Michał Dydek (ewaluacja) — Claude Code (Claude Opus 5.5). Generowanie kodu skryptów ewaluacji (`run_eval.py`, `summarize.py`) i testów.
- Maciej Brzeżawski (symulator) — Cursor (agent AI, Claude Opus 5.5). Generowanie kodu symulatora i testów, uproszczenie wzoru ET₀, walidacja komend, tryb synchroniczny i dokumentacja symulatora. Kod przejrzany, uruchomiony i przetestowany przez autora.



## Wkład indywidualny


| Osoba             | Za co odpowiadała                                                                                                                                                   | Najważniejsze pliki / commity                                                                                             |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Maciej Brzeżawski | symulator pola: model wody i pogody, zakłócenia i awarie (konfiguracja i na żywo), walidacja komend, log prawdy, tryb synchroniczny; kontrakt po stronie symulatora | `simulator/`, `tests/test_simulator.py`, `docs/simulator.md`, `CHANGELOG.md`; commit `3e03ab9` (faza 2) i poprawki fazy 3 |
| Michał Dydek | ewaluacja: metryki M1–M3 i powody odrzuceń z logu prawdy, uruchamianie całej ewaluacji jedną komendą (warianty × scenariusze × seedy), punkt odniesienia bez nawadniania, wyniki fazy 2 | `eval/`, `tests/test_eval.py`; commit `a6cc208` (faza 2) i ewaluacja fazy 3 |


