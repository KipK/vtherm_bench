"""Machine configuration: where the source repositories and the cache live.

The configuration is a YAML file outside the repository (default ``~/.config/vtbench/config.yaml``, or the path in
``VTBENCH_CONFIG``)::

    repositories:
      vtherm_smartpi: /path/to/vtherm_smartpi
      vtherm_api: /path/to/vtherm_api
    cache_dir: ~/.cache/vtbench
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("~/.config/vtbench/config.yaml")
DEFAULT_CACHE_DIR = Path("~/.cache/vtbench")
CONFIG_ENV = "VTBENCH_CONFIG"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class MachineConfig:
    repositories: dict[str, Path] = field(default_factory=dict)
    cache_dir: Path = DEFAULT_CACHE_DIR.expanduser()

    @property
    def arms_dir(self) -> Path:
        return self.cache_dir / "arms"

    @property
    def runs_dir(self) -> Path:
        return self.cache_dir / "runs"

    def repository(self, name: str) -> Path:
        try:
            return self.repositories[name]
        except KeyError:
            raise ConfigError(f"repository '{name}' is not declared in the machine configuration") from None


def load_config(path: Path | None = None) -> MachineConfig:
    if path is None:
        path = Path(os.environ.get(CONFIG_ENV, str(DEFAULT_CONFIG_PATH))).expanduser()
    if not path.exists():
        raise ConfigError(f"machine configuration not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    unknown = set(data) - {"repositories", "cache_dir"}
    if unknown:
        raise ConfigError(f"{path}: unknown keys {sorted(unknown)}")
    repositories = {str(k): Path(str(v)).expanduser() for k, v in (data.get("repositories") or {}).items()}
    cache_dir = Path(str(data.get("cache_dir", DEFAULT_CACHE_DIR))).expanduser()
    return MachineConfig(repositories=repositories, cache_dir=cache_dir)
