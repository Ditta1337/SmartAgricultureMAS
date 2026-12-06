# Obliczenia rozpowszechnione – szkielet projektu (2026/27)

Minimalny działający przykład: **broker MQTT + symulator + agenci jako osobne procesy +
logi do ewaluacji**. Domena (ogrzewanie dwóch sal) jest tylko przykładem – zastąpcie ją
swoim modelem z fazy 1, zachowując zasady poniżej.

## Struktura

```
docker-compose.yml     broker MQTT (Mosquitto)
simulator/sim.py       symulator: model środowiska, seed, szum, logi JSONL
simulator/config.json  parametry przebiegu (seed, liczba kroków, szum, ...)
agents/rule_agent.py   przykładowy agent regułowy (wariant klasyczny)
contracts/api.md       kontrakt API: tematy MQTT i formaty JSON (szablon do faz 1–5)
eval/summarize.py      metryki per przebieg + średnia i odchylenie z wielu przebiegów
runs/                  wyniki przebiegów (nie commitujemy)
```

## Uruchomienie (ok. 5 minut)

Wymagania: Python 3.10+, Docker (albo dowolny broker MQTT na localhost:1883).

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
docker compose up -d                                  # broker MQTT

# terminale 1 i 2: agenci
python agents/rule_agent.py --room sala_101
python agents/rule_agent.py --room sala_102

# terminal 3: symulator (agenci kończą pracę razem z nim)
python simulator/sim.py --seed 1 --run-id seed1
```

Powtórzcie dla kilku seedów (np. 1–5), a potem:

```bash
python eval/summarize.py runs/*
```

## Zasady, których się trzymamy przez cały projekt

1. **Rozproszenie:** każdy agent to osobny proces; komunikacja tylko przez broker.
2. **Kontrakt:** oba warianty MAS (klasyczny i z LLM) używają tego samego `contracts/api.md`
   – tych samych czujników i tych samych akcji.
3. **Powtarzalność:** seed ustala losową część świata (obecność osób, szum, gubienie próbek).
   Czas reakcji agentów przez sieć może się różnić między przebiegami – dlatego wyniki
   podajemy jako średnią i rozrzut z co najmniej 5 przebiegów.
4. **Logi:** wszystko, co będzie potrzebne do ewaluacji, trafia do `runs/<run_id>/events.jsonl`.
   W wariancie z LLM logujcie dodatkowo prompt, odpowiedź, liczbę tokenów i czas odpowiedzi.
5. **Sekrety:** klucze API tylko w `.env` (wzór w `.env.example`), nigdy w repozytorium.
6. **Dane:** wyłącznie syntetyczne, bez prawdziwych danych osobowych.
7. **Wersje:** po każdej fazie tag w repozytorium: `faza-1`, `faza-2`, ... `faza-5`.

## Deklaracja użycia narzędzi AI

Na końcu README każdego projektu: jakich narzędzi AI użyliście (np. do pisania kodu
lub tekstu) i do czego. Każda osoba musi umieć wyjaśnić kod ze swojej części.
