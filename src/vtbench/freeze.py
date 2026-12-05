"""Freeze of a bench: the hashes of everything that can change a result.

``freeze.json`` in the bench folder records the description, the files it points to, every arm and dependency
snapshot, the source of the tool and the Python environment. A lot runs only when a fresh computation equals the
recorded freeze, and the check is repeated after the lot. The freeze id (hash of the record) names the run data.
"""

from __future__ import annotations

import importlib.metadata
import json
import platform
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .arms import BenchTrees, verify_snapshot
from .description import BenchDescription
from .hashing import sha256_file, sha256_json, tree_digest

FREEZE_FILE_NAME = "freeze.json"
KEY_PACKAGES = ("numpy", "scipy", "homeassistant")


def environment_record() -> dict:
    distributions = sorted(
        f"{dist.metadata['Name'].lower()}=={dist.version}" for dist in importlib.metadata.distributions()
        if dist.metadata["Name"] and dist.metadata["Name"].lower() != "vtbench"
    )
    versions = {}
    for name in KEY_PACKAGES:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    return {
        "python": platform.python_version(),
        "packages": versions,
        "distributions_sha256": sha256_json(distributions),
        "distribution_count": len(distributions),
    }


def tool_record() -> dict:
    package_root = Path(__file__).resolve().parent
    digest, count = tree_digest(package_root)
    return {"version": __version__, "source_sha256": digest, "source_file_count": count}


def compute_freeze(description: BenchDescription, trees: BenchTrees) -> dict:
    return {
        "bench": description.name,
        "description_sha256": sha256_file(description.path),
        "bench_files": {p.as_posix(): sha256_file(description.folder / p) for p in description.referenced_files()},
        "arms": {name: snap.as_record() for name, snap in sorted(trees.arms.items())},
        "dependencies": {name: snap.as_record() for name, snap in sorted(trees.dependencies.items())},
        "tool": tool_record(),
        "environment": environment_record(),
    }


def freeze_id(record: dict) -> str:
    return sha256_json(record)[:16]


@dataclass(frozen=True)
class FreezeCheck:
    ok: bool
    differences: list[str]
    recorded_id: str | None
    current_id: str


def _diff(recorded, current, prefix: str = "") -> list[str]:
    if isinstance(recorded, dict) and isinstance(current, dict):
        out = []
        for key in sorted(set(recorded) | set(current)):
            where = f"{prefix}.{key}" if prefix else str(key)
            if key not in recorded:
                out.append(f"{where}: added")
            elif key not in current:
                out.append(f"{where}: removed")
            else:
                out.extend(_diff(recorded[key], current[key], where))
        return out
    return [] if recorded == current else [f"{prefix}: {recorded!r} -> {current!r}"]


def write_freeze(description: BenchDescription, trees: BenchTrees) -> tuple[Path, str]:
    record = compute_freeze(description, trees)
    path = description.folder / FREEZE_FILE_NAME
    payload = {"freeze_id": freeze_id(record), "record": record}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path, payload["freeze_id"]


def check_freeze(description: BenchDescription, trees: BenchTrees) -> FreezeCheck:
    """Compare a fresh computation (snapshot files re-hashed) with ``freeze.json``."""
    current = compute_freeze(description, trees)
    differences = [d for snap in [*trees.arms.values(), *trees.dependencies.values()]
                   if (d := verify_snapshot(snap)) is not None]
    path = description.folder / FREEZE_FILE_NAME
    if not path.is_file():
        return FreezeCheck(False, differences + [f"{path}: no freeze recorded"], None, freeze_id(current))
    stored = json.loads(path.read_text(encoding="utf-8"))
    differences += _diff(stored["record"], current)
    return FreezeCheck(not differences, differences, stored["freeze_id"], freeze_id(current))
