"""Freeze of a bench: the hashes of everything that can change a result.

``freeze.json`` in the bench folder records two parts:

- ``runs``: what can change a run: the description without its evaluation and documentation sections, the files of the
  arms (patches, archives), every arm and dependency snapshot, the catalog entries of the cells, the simulation code of
  the tool (simulation engine, description, catalog and arm code, the bench's algorithm adapter; not the modules of
  the other adapters) and the Python environment. Its hash is the freeze id, which names the lot folder. The runs
  themselves are stored under a key of their own inputs (``runner/store.py``): a lot of a new freeze reuses every
  stored run whose key is unchanged. The orchestration (``runner/``: processes, scheduling, progress, memory watch)
  and the report are outside it: they decide where and when a run executes, not what it computes (tests cover them).
- ``evaluation``: what can change the evaluation of the same runs: the evaluation sections of the description, the
  bench's ``metrics.py``, its ``references.json`` (reference values measured by ``vtbench reference``) and the metric
  and evaluation code of the tool. Its hash is the evaluation id.

Besides, the record holds the hash of the whole description file and of the whole tool source: any change of them
needs a refreeze before a lot. A lot runs only when a fresh computation equals the recorded freeze, and the check is
repeated after the lot. A refreeze that changes only the evaluation part keeps the freeze id (the runs stay valid) and
is logged in ``evaluation_changes``.
"""

from __future__ import annotations

import datetime as _dt
import importlib.metadata
import json
import platform
from dataclasses import dataclass
from pathlib import Path

from . import __version__, catalog
from .arms import BenchTrees, verify_snapshot
from .description import BenchDescription
from .hashing import sha256_file, sha256_json, tree_digest

FREEZE_FILE_NAME = "freeze.json"
KEY_PACKAGES = ("numpy", "scipy", "homeassistant")
# Parts of the tool source (relative to the package root) that compute metrics and verdicts: they never change a run.
EVALUATION_CODE = ("metrics/", "evaluation/")
# Parts of the tool source that change neither a run nor an evaluation (command line, orchestration of the runs,
# reports, checks, the reference measurement: its values enter the evaluation through the bench's references.json).
OTHER_CODE = ("cli.py", "freeze.py", "trace_diff.py", "runner/", "report/", "reference.py", "threads.py")
CATALOG_KINDS = (("plants", "plant"), ("emitters", "emitter"), ("sensors", "sensor"), ("actuators", "actuator"))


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


def _package_root() -> Path:
    return Path(__file__).resolve().parent


def _is_evaluation_code(rel: str) -> bool:
    return rel.startswith(EVALUATION_CODE)


def _is_simulation_code(rel: str) -> bool:
    return not rel.startswith(EVALUATION_CODE) and not rel.startswith(OTHER_CODE)


def _other_adapter_files(algorithm: str) -> frozenset[str]:
    """Source files of the algorithm adapters other than ``algorithm``: they never run in its benches."""
    from .algorithms.base import all_adapters

    return frozenset(f for name, adapter in all_adapters().items() if name != algorithm
                     for f in adapter.source_files)


def tool_record() -> dict:
    digest, count = tree_digest(_package_root())
    return {"version": __version__, "source_sha256": digest, "source_file_count": count}


def simulation_code_record(algorithm: str) -> dict:
    others = _other_adapter_files(algorithm)
    digest, count = tree_digest(_package_root(), include=lambda rel: _is_simulation_code(rel) and rel not in others)
    return {"version": __version__, "sha256": digest, "file_count": count}


def evaluation_code_record() -> dict:
    digest, count = tree_digest(_package_root(), include=_is_evaluation_code)
    return {"sha256": digest, "file_count": count}


def catalog_record(description: BenchDescription) -> dict:
    """Hash of every catalog entry the cells use, by ``kind/name``."""
    out = {}
    for cell in description.cells.values():
        for kind, attr in CATALOG_KINDS:
            name = getattr(cell, attr)
            out[f"{kind}/{name}"] = catalog.entry_hash(kind, name)
    return dict(sorted(out.items()))


def compute_freeze(description: BenchDescription, trees: BenchTrees) -> dict:
    from .reference import REFERENCES_FILE

    metrics_file = description.bench_metrics_file
    references_file = description.folder / REFERENCES_FILE
    bench_files = {metrics_file.name: sha256_file(metrics_file)} if metrics_file else {}
    if references_file.is_file():
        bench_files[REFERENCES_FILE] = sha256_file(references_file)
    return {
        "bench": description.name,
        "description_sha256": sha256_file(description.path),
        "tool": tool_record(),
        "runs": {
            "description_sha256": sha256_json(description.run_inputs_data()),
            "bench_files": {p.as_posix(): sha256_file(description.folder / p)
                            for p in description.referenced_files()},
            "arms": {name: snap.as_record() for name, snap in sorted(trees.arms.items())},
            "dependencies": {name: snap.as_record() for name, snap in sorted(trees.dependencies.items())},
            "catalog": catalog_record(description),
            "simulation_code": simulation_code_record(description.algorithm),
            "environment": environment_record(),
        },
        "evaluation": {
            "description_sha256": sha256_json(description.evaluation_data),
            "bench_files": bench_files,
            "evaluation_code": evaluation_code_record(),
        },
    }


def freeze_id(record: dict) -> str:
    """Name of the run data: hash of the run inputs."""
    return sha256_json(record["runs"])[:16]


def evaluation_id(record: dict) -> str:
    return sha256_json(record["evaluation"])[:16]


@dataclass(frozen=True)
class FreezeCheck:
    ok: bool
    differences: list[str]
    recorded_id: str | None
    current_id: str
    recorded_evaluation_id: str | None = None
    current_evaluation_id: str | None = None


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


def read_freeze(description: BenchDescription) -> dict | None:
    path = description.folder / FREEZE_FILE_NAME
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def write_freeze(description: BenchDescription, trees: BenchTrees) -> tuple[Path, str]:
    record = compute_freeze(description, trees)
    path = description.folder / FREEZE_FILE_NAME
    payload = {"freeze_id": freeze_id(record), "evaluation_id": evaluation_id(record), "record": record}
    previous = read_freeze(description)
    changes = list((previous or {}).get("evaluation_changes", []))
    if (previous and previous.get("freeze_id") == payload["freeze_id"]
            and previous.get("evaluation_id") not in (None, payload["evaluation_id"])):
        changes.append({"at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "from": previous["evaluation_id"], "to": payload["evaluation_id"]})
    if changes:
        payload["evaluation_changes"] = changes
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path, payload["freeze_id"]


def check_freeze(description: BenchDescription, trees: BenchTrees) -> FreezeCheck:
    """Compare a fresh computation (snapshot files re-hashed) with ``freeze.json``."""
    current = compute_freeze(description, trees)
    differences = [d for snap in [*trees.arms.values(), *trees.dependencies.values()]
                   if (d := verify_snapshot(snap)) is not None]
    stored = read_freeze(description)
    if stored is None:
        path = description.folder / FREEZE_FILE_NAME
        return FreezeCheck(False, differences + [f"{path}: no freeze recorded"], None, freeze_id(current),
                           None, evaluation_id(current))
    if "runs" not in stored["record"]:
        differences.append("freeze.json: recorded by an earlier version of the tool (no run/evaluation parts)")
    else:
        differences += _diff(stored["record"], current)
    return FreezeCheck(not differences, differences, stored["freeze_id"], freeze_id(current),
                       stored.get("evaluation_id"), evaluation_id(current))
