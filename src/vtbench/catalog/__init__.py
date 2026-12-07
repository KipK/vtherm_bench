"""Catalog of named physical components: plants, emitters, sensors, actuators.

The entries are YAML files of the ``catalog/`` folder of the repository (one file per kind, one mapping per entry).
Names describe the physics (``two_node_slow_heavy_walls``, ``delay_70s_lag_520s``); ``note`` is free text.
"""

from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path

import yaml

CATALOG_ENV = "VTBENCH_CATALOG"
KINDS = ("plants", "emitters", "sensors", "actuators")

FIELDS = {
    "plants": ({"kind", "heater_power_w", "air_capacity_j_per_c", "air_outdoor_w_per_c"},
               {"mass_capacity_j_per_c", "air_mass_w_per_c", "mass_outdoor_w_per_c", "note"}),
    "emitters": ({"delay_s", "lags_s"}, {"note"}),
    "sensors": ({"sampling_s", "quantum_c", "noise_half_width_c", "report_delta_c", "min_interval_s", "heartbeat_s",
                 "outdoor_quantum_c"}, {"outdoor_decimals", "note"}),
    "actuators": ({"kind", "cycle_min"},
                  {"valve_min_change_percent", "valve_min_period_min", "emission_curve", "min_opening_degree",
                   "max_opening_degree", "opening_threshold", "max_closing_degree", "backlash_percent", "note"}),
}


class CatalogError(Exception):
    pass


def catalog_dir() -> Path:
    env = os.environ.get(CATALOG_ENV)
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parents[3] / "catalog"


@lru_cache(maxsize=None)
def _load_kind(folder: str, kind: str) -> dict:
    path = Path(folder) / f"{kind}.yaml"
    if not path.is_file():
        raise CatalogError(f"catalog file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    required, optional = FIELDS[kind]
    for name, entry in data.items():
        if not isinstance(entry, dict):
            raise CatalogError(f"{path}: {name}: expected a mapping")
        missing, unknown = required - set(entry), set(entry) - required - optional
        if missing or unknown:
            raise CatalogError(f"{path}: {name}: missing {sorted(missing)}, unknown {sorted(unknown)}")
    return data


def entry(kind: str, name: str) -> dict:
    """The catalog entry ``name`` of ``kind`` (a copy)."""
    if kind not in KINDS:
        raise CatalogError(f"unknown catalog kind '{kind}'")
    data = _load_kind(str(catalog_dir()), kind)
    if name not in data:
        raise CatalogError(f"unknown {kind[:-1]} '{name}' (known: {sorted(data)})")
    return dict(data[name])


def entry_hash(kind: str, name: str) -> str:
    """sha256 of the canonical text of one entry (part of the freeze)."""
    text = yaml.safe_dump({name: entry(kind, name)}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()
