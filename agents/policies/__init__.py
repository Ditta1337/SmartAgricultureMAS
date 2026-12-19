"""Moduły decyzyjne PlannerAgenta, wybierane kluczem planner.policy w agents/config.json.

Polityka to obiekt z metodą decide(beliefs) -> {"items": [...], "rationale": str, "notes": {...}}.
beliefs opisuje PlannerAgent._beliefs(). W fazie 4 wystarczy dopisać tu "llm".
"""
from policies.rules import RulesPolicy

POLICIES = {"rules": RulesPolicy}


def make_policy(name, cfg):
    if name not in POLICIES:
        raise ValueError(f"nieznana polityka '{name}', dostępne: {sorted(POLICIES)}")
    return POLICIES[name](cfg)
