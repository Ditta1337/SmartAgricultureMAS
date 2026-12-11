"""Wczytywanie konfiguracji symulatora.

Plik konfiguracyjny może dziedziczyć po innym (klucz "extends", ścieżka względna
do pliku) i wskazywać profil zakłóceń (klucz "profile": low | medium | high
z pliku profiles.json). Kolejność nakładania (późniejsze nadpisuje wcześniejsze):

    plik bazowy (extends)  ->  profil zakłóceń  ->  bieżący plik  ->  argumenty CLI
"""
import copy
import json
from pathlib import Path

PROFILES_PATH = Path(__file__).with_name("profiles.json")


def deep_merge(base, override):
    """Rekurencyjnie scala słowniki; listy i wartości proste są nadpisywane w całości."""
    out = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def _load_raw(path, _seen=None):
    path = Path(path).resolve()
    seen = _seen or set()
    if path in seen:
        raise ValueError(f"cykliczne 'extends' w {path}")
    seen.add(path)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    parent = cfg.pop("extends", None)
    if parent:
        cfg = deep_merge(_load_raw(path.parent / parent, seen), cfg)
    return cfg


def load_config(path, overrides=None):
    raw = _load_raw(path)
    profile = raw.get("profile")
    cfg = {}
    if profile:
        profiles = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
        if profile not in profiles:
            raise ValueError(f"nieznany profil zakłóceń '{profile}', dostępne: {sorted(profiles)}")
        cfg = {"disturbances": profiles[profile]}
    cfg = deep_merge(cfg, raw)
    if overrides:
        cfg = deep_merge(cfg, overrides)
    return cfg
