"""LoggerAgent: zapis rozmów i decyzji agentów (wariant A, faza 3).

Zapisuje wiadomości agentów z agro/# (bez surowych odczytów czujników) do
runs/<run_id>/agents.jsonl, a po agro/control stop podsumowanie komunikacji
(liczba i rozmiar wiadomości, performatywy, werdykty, czas decyzji p50/p95)
do runs/<run_id>/agents_summary.json. Prawdziwy stan świata zapisuje symulator.

    python agents/logger_agent.py
"""
import json
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from common import PREFIX, Agent, main_for

TOPICS = ["control", "agents/+/msg", "plan", "plan/verdict", "log/decision", "notify",
          "actuators/+/set", "actuators/+/ack", "event", "zone/+/state"]


RUN_ID = re.compile(r"[\w.-]{1,128}")


def safe_run_id(run_id):
    """run_id z agro/control trafia do ścieżki pliku, więc bez separatorów i '..'."""
    if isinstance(run_id, str) and RUN_ID.fullmatch(run_id) and ".." not in run_id:
        return run_id
    return None


def percentile(values, q):
    v = sorted(values)
    return v[min(len(v) - 1, int(round(q * (len(v) - 1))))] if v else None


class LoggerAgent(Agent):
    def __init__(self, cfg, runs_dir="runs", log=print):
        self.runs_dir = Path(runs_dir) if runs_dir else None
        super().__init__("logger", cfg, log)
        self.subscriptions = [f"{PREFIX}/{t}" for t in TOPICS]
        self.file = None

    def reset(self):
        self.run_id = None
        self.counts = Counter()
        self.bytes = 0
        self.latencies = []
        self.verdicts = Counter()
        self.rejected = Counter()
        self.records = []

    def handle(self, topic, data):
        if topic == f"{PREFIX}/control" and isinstance(data, dict):
            if data.get("event") == "start":
                self._open(data.get("run_id"))
            elif data.get("event") == "stop" and self.run_id is None:
                # logger wystartował po początku przebiegu: zapisujemy to, co zebrał
                self._open(data.get("run_id"), keep=True)
            self._write(topic, data)
            if data.get("event") == "stop":
                self._close()
                self.stopped = True
            return []
        self._write(topic, data)
        return []

    def _open(self, run_id, keep=False):
        run_id = safe_run_id(run_id)
        if run_id is None:
            self.log("[logger] niepoprawny run_id w agro/control, nie zapisuję do pliku")
            return
        if not keep:
            self._close()
            self.reset()
        buffered, self.records = self.records, []
        self.run_id = run_id
        if self.runs_dir:
            d = self.runs_dir / run_id
            d.mkdir(parents=True, exist_ok=True)
            self.file = (d / "agents.jsonl").open("w", encoding="utf-8", buffering=1)
            for line in buffered:
                self.file.write(line + "\n")
        else:
            self.records = buffered
        self.log(f"[logger] zapisuję rozmowy agentów przebiegu {run_id}"
                 + (f" (od środka przebiegu, {len(buffered)} wcześniejszych wiadomości)" if keep else ""))

    def _write(self, topic, data):
        line = json.dumps({"wall_time": round(time.time(), 3), "topic": topic, "payload": data}, ensure_ascii=False)
        self.bytes += len(line)
        if self.file:
            self.file.write(line + "\n")
        else:
            self.records.append(line)
        parts = topic.split("/")
        if not isinstance(data, dict):
            return
        if parts[1] in ("agents", "plan"):
            kind = "/".join(parts[1:2] + parts[3:]) if parts[1] == "agents" else "/".join(parts[1:])
            self.counts[f"{kind} {data.get('type')}:{data.get('performative')}"] += 1
        elif parts[1] == "log":
            self.verdicts[data.get("verdict")] += 1
            if isinstance(data.get("latency_ms"), (int, float)):
                self.latencies.append(data["latency_ms"])
        elif parts[1] == "actuators" and parts[3] == "ack":
            self.counts["ack"] += 1
            if not data.get("accepted"):
                self.rejected[data.get("reason")] += 1
        else:
            self.counts[parts[1]] += 1

    def summary(self):
        agent_msgs = sum(v for k, v in self.counts.items() if ":" in k)
        return {"run_id": self.run_id, "agent_messages": agent_msgs, "bytes_logged": self.bytes,
                "by_type": dict(sorted(self.counts.items())), "verdicts": dict(self.verdicts),
                "commands_rejected": dict(self.rejected),
                "decision_latency_ms": {"p50": percentile(self.latencies, 0.5),
                                        "p95": percentile(self.latencies, 0.95),
                                        "mean": round(statistics.mean(self.latencies), 2) if self.latencies else None}}

    def _close(self):
        if self.run_id is None:
            return
        s = self.summary()
        if self.file:
            self.file.close()
            self.file = None
            (self.runs_dir / self.run_id / "agents_summary.json").write_text(
                json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
        self.log(f"[logger] {self.run_id}: {s['agent_messages']} wiadomości agentów, werdykty {s['verdicts']}, "
                 f"odrzucone komendy {s['commands_rejected']}")


def main():
    main_for(lambda args, cfg: LoggerAgent(cfg, args.runs_dir), "LoggerAgent (zapis rozmów agentów)",
             lambda ap: ap.add_argument("--runs-dir", default="runs"))


if __name__ == "__main__":
    main()
