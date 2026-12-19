"""Wariant A bez brokera: World + wszyscy agenci na szynie w pamięci.

Kolejność jak w Runner.run() (simulator/sim.py): komendy z kroku t trafiają do świata
na początku kroku t+1 (pompa przed zaworami), ack idą na szynę, potem observe() i step().
Szyna doręcza wiadomości po kolei według subskrypcji (z wildcardami MQTT).
"""
import json
import sys
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulator"))
sys.path.insert(0, str(ROOT / "agents"))

from common import load_config as load_agent_config, topic_matches  # noqa: E402
from config import load_config  # noqa: E402
from run_mas import build_agents  # noqa: E402
from world import World  # noqa: E402

BASE = ROOT / "simulator" / "config.json"
SCEN = ROOT / "simulator" / "scenarios"
TPD = 96


class Bus:
    def __init__(self, agents):
        self.agents = agents
        self.queue = deque()
        self.commands = []
        self.messages = []          # (tick, temat, payload) wszystko, co opublikowali agenci

    def publish(self, topic, payload, source=None):
        self.queue.append((topic, json.loads(json.dumps(payload)), source))
        self.drain()

    def drain(self):
        while self.queue:
            topic, payload, source = self.queue.popleft()
            if source == "agent":
                self.messages.append((topic, payload))
                if topic.startswith("agro/actuators/") and topic.endswith("/set"):
                    self.commands.append((topic.split("/")[2], payload, len(self.commands)))
            for agent in list(self.agents):
                if agent.stopped and topic != "agro/control":
                    continue
                if any(topic_matches(s, topic) for s in agent.subscriptions):
                    for t, p, _ in agent.handle(topic, payload):
                        self.queue.append((t, json.loads(json.dumps(p)), "agent"))


def simulate(path=BASE, ticks=4 * TPD, agent_set=None, kill=None, agent_cfg=None, **over):
    """Zwraca (log prawdy, szyna). kill: {tick: [agent_id, ...]} – agenci "zabici" w danym kroku."""
    world = World(load_config(path, over))
    cfg = load_agent_config(overrides=agent_cfg)
    agents = agent_set if agent_set is not None else build_agents(cfg, log=lambda m: None)
    bus = Bus(agents)
    log = []
    bus.publish("agro/control", {"event": "start", "run_id": "test"})
    for _ in range(ticks):
        for agent_id in (kill or {}).get(world.tick, []):
            bus.agents = [a for a in bus.agents if a.agent_id != agent_id]
        log += world.begin_tick()
        cmds, bus.commands = sorted(bus.commands, key=lambda c: (c[0] != "pump_P1", c[0], c[2])), []
        for act, payload, _ in cmds:
            ack, rec = world.handle_command(act, json.dumps(payload))
            log.append(rec)
            bus.publish(f"agro/actuators/{act}/ack", ack)
        out, recs = world.observe()
        log += recs
        for topic, payload, _ in out:
            bus.publish(f"agro/{topic}", payload)
        world.step()
    bus.publish("agro/control", {"event": "stop", "run_id": "test"})
    return log, bus


def states(log):
    return [r for r in log if r["type"] == "state"]


def in_band(log, zone):
    st = states(log)
    return sum(1 for s in st if s["zones"][zone]["theta_stress"] <= s["zones"][zone]["theta"]
               <= s["zones"][zone]["theta_fc"]) / len(st)


def stress_hours(log, zone):
    return sum(1 for s in states(log) if s["zones"][zone]["theta"] < s["zones"][zone]["theta_stress"]) / 4
