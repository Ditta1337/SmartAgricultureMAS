# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Student project (AGH): predictive irrigation of a 2 ha field split into 4 zones (`Z1`…`Z4`). Two
multi-agent system variants are compared on the same simulator: classic rule-based MAS (**A**) vs.
MAS with an LLM planner (**B**). Docs, code comments, CLI help and log messages are in **Polish** —
keep new ones in Polish to match.

Work is organised in phases tagged `faza-1` … `faza-5`. Phase 2 (simulator, visualizer, a single
rule-based agent) is in progress. The full agent set (Sensor/Planner/Safety/Valve/Resource,
phase 3) and the LLM variant (phase 4) are not implemented yet.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt  # only dep: paho-mqtt>=2.0
docker compose up -d                                   # Mosquitto: 1883 (MQTT), 127.0.0.1:19001 (WebSocket)

python simulator/sim.py --seed 1                       # default config = scenario S1, 14 days, 0.5 s/tick
python simulator/sim.py --config simulator/scenarios/S5.json --seed 3
python simulator/sim.py --set disturbances.dropout.prob=0.2 --days 2 --tick-real-seconds 0.1
python simulator/sim.py --offline --tick-real-seconds 0 --run-id a   # no broker, model only

python simulator/sim.py --sync --tick-real-seconds 0 --seed 3 # next tick only after agents go quiet (deterministic with agents)

python simulator/inject.py pump_offline --duration-h 6 # live fault injection (needs running sim)
python simulator/inject.py phantom_forecast --in-h 10 --mm 12 # live false rain forecast
python simulator/probe.py                              # sends 16 valid/invalid commands, checks acks

python -m unittest discover tests                      # all tests (no broker needed)
python -m unittest tests.test_simulator.TestValidation.test_rejections   # single test

cd visualizer && npm ci && npm run dev                 # live visualizer (Node 22.12+); npm run build = tsc check + vite build
```

Run output goes to `runs/<run_id>/events.jsonl` + `config.json` (gitignored).

## Architecture

**Everything talks over MQTT; each agent is a separate process.** The single source of truth for
topics, payloads, sensor/actuator ids and ack rejection codes is `contracts/api.md`. Any change to
the contract must be justified in `CHANGELOG.md` (required since tag `faza-1`). Both MAS variants
must use the identical contract; only `PlannerAgent` differs between A and B.

Two topic namespaces with a hard boundary:
- `agro/#` — what agents see (sensors, forecast, device states, clock, actuator `set`/`ack`, and
  agent-to-agent topics like `agro/plan`, `agro/plan/verdict`, `agro/log/decision`).
- `sim/#` — operator/visualizer/eval only (`sim/inject`, `sim/inject/ack`, `sim/truth/state`,
  `sim/truth/event`). **Agents must never subscribe to `sim/#`, read `runs/`, or import simulator
  code** — they know the world only from `agro/#`.

### Simulator (`simulator/`)

- `world.py` — `World`: pure model, no MQTT. Bucket water-balance per zone, pump/tank/valves,
  sensor noise/dropout/delay/drift, faults, command validation (`handle_command` →
  `_validate_and_apply` returns `(ack, log_record)`). Testable directly.
- `sim.py` — `Runner`: MQTT wrapper around `World`. Per tick: `begin_tick()` → live injections →
  queued commands (sorted pump first, then valves Z1…Z4, then arrival order) → `observe()` (publish
  `agro/clock` first, then the rest) → `step()`. Commands received during a tick execute at the
  start of the next.
- `weather.py` — weather + forecast pre-generated from seed (incl. phantom/false forecasts).
- `config.py` — config layering: `extends` base file → disturbance `profile` (`profiles.json`:
  low/medium/high) → current file → CLI `--set`/`--seed`/`--days`. Scenarios `scenarios/S1…S5.json`
  extend `config.json`. Disturbances and faults are changed via config, not code.

**Determinism is a core invariant:** same seed + config ⇒ identical truth log (except `wall_time`
in `run_start`/`run_end`). Separate RNG streams (`weather`, `forecast`, `sensors`, `devices`);
weather is pre-generated and sensor noise draws a fixed count of numbers per sensor per tick, so
agent actions never perturb weather or noise. Preserve this when touching `world.py`/`weather.py`
(`tests/test_simulator.py::TestDeterminism` checks it).

Full model equations, disturbance keys, fault schema and truth-log record types: `docs/simulator.md`.

### Visualizer (`visualizer/`)

Vite + TypeScript single page (`main.ts`), connects to `ws://127.0.0.1:19001/mqtt`, subscribes to
`sim/truth/*`, can publish `sim/inject`, and can load a saved `runs/<id>/events.jsonl` offline.

### Agent (`agents/rule_agent.py`)

Phase-2 rule-based irrigation agent (single process). `IrrigationAgent.handle(topic, data)` is pure
logic returning `(topic, payload, qos)` commands; MQTT/paho lives only in `main()`. Decisions fire
on `agro/clock` with hysteresis thresholds per zone (hardcoded agronomic START/STOP, not read from
simulator config). `tests/test_rule_agent.py` drives `World` + agent without a broker, mirroring
`Runner.run()` ordering (commands from tick t applied at t+1, pump before valves).
Run: `python agents/rule_agent.py` (before `sim.py`; exits on `agro/control` stop).

### Evaluation (`eval/`)

`eval/run_eval.py` runs variants × scenarios × seeds (agents + `sim.py --sync`; variant → agent
processes in `VARIANTS`) into `runs/eval_<variant>_<scenario>_<days>d_seed<N>` and prints the tables.
`eval/summarize.py runs/*` computes M1 (m³/ha), M2 (% zone-steps in `[theta_stress, theta_fc]`),
M3 (zone-hours below `theta_stress`) and command/rejected counts from `runs/*/events.jsonl`, and
prints Markdown tables with mean ± std. dev. per group (directory name up to `_seed<N>`). Phase-2 results (3 seeds, 2 days):
`eval/results_faza2.md`. M4 is not implemented yet. Final results: mean ± spread over ≥ 5 runs.

## Project rules (from README)

- Variant B must additionally log prompt, response, token counts and response latency
  (`agro/log/decision` has `tokens_in`, `tokens_out`, `latency_ms`, `fallback`).
- API keys only in `.env` (template `.env.example`), never committed. Synthetic data only.
- Every actuator command must carry a non-empty `reason`; invalid actions are rejected and logged
  as evaluation data, not errors to hide.
