"""Run store of a bench: every run under a key of its own inputs, shared by the lots of all its freezes.

A run is stored in ``<cache>/runs/<bench>/store/<run key>/`` (``trace.npz``, ``record.json``, ``metrics.json``,
``error.json`` as before, plus ``key.json``: the key and the inputs it hashes). The run key hashes what can change the
run and nothing else:

- the resolved run specification (``dataclasses.asdict`` of the ``RunSpec``: arm and cell names, seed, duration,
  plant, emitter, sensor, actuator, outdoor and setpoint programs, learning start, noise streams, options, timed
  events and plant changes, handler, clock), which is also the ``spec`` of its ``record.json``;
- the hashes of the four catalog entries of its cell (plant, emitter, sensor, actuator);
- the key of its arm snapshot (commit, patch, archive) and the keys of every dependency snapshot of the bench;
- the algorithm, the simulation code of the tool for that algorithm (the freeze's ``simulation_code`` digest) and
  the Python environment record (the freeze's ``environment``).

The bench description outside the run (other arms, cells or seeds, notes, the reference arm, the question, the
pilot, the evaluation sections) is not in the key: adding seeds, cells or arms to a bench leaves the keys of the
existing runs unchanged. A lot (``<cache>/runs/<bench>/<freeze id>/``) holds ``runs.json`` (run id -> key) and one
relative symbolic link per run, ``<arm>/<cell>/seed_<n>`` -> ``../../../store/<key>``, so every reader of a lot folder
(evaluation, report, identity check) reads the runs through it unchanged.

A stored run is done when its ``key.json`` holds its key, its ``record.json`` and ``trace.npz`` exist, no
``error.json`` was written after it, and the record's specification and arm snapshot are the ones of the key.

``migrate_lot`` moves the run folders of a lot of the old layout (real folders under the lot, keyed by the freeze
id) into the store, without changing a byte of them, when that lot belongs to the current freeze (its run inputs are
then the current ones) and every record holds the current specification and arm snapshot.
"""

from __future__ import annotations

import dataclasses
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ..arms import BenchTrees
from ..description import BenchDescription
from ..evaluation.lot import ERROR_FILE, RECORD_FILE, TRACE_FILE, run_dir, write_json_atomic
from ..hashing import sha256_json, tree_digest

STORE_DIR = "store"
KEY_FILE = "key.json"
INDEX_FILE = "runs.json"
KEY_FORMAT = 1                    # version of the key material: a change makes every key new
KEY_LENGTH = 20                   # hex characters of the key


class StoreError(Exception):
    pass


def store_root(bench_runs: Path) -> Path:
    """``<cache>/runs/<bench>/store``."""
    return bench_runs / STORE_DIR


def key_context(description: BenchDescription, trees: BenchTrees) -> dict:
    """Key material shared by every run of the bench (computed once per command)."""
    from ..freeze import environment_record, simulation_code_record

    return {
        "format": KEY_FORMAT,
        "algorithm": description.algorithm,
        "dependencies": {name: snap.key for name, snap in sorted(trees.dependencies.items())},
        "simulation_code": simulation_code_record(description.algorithm)["sha256"],
        "environment": environment_record(),
    }


def _json_value(value):
    """The value as JSON reads it back (tuples become lists): the form of ``record.json``."""
    return json.loads(json.dumps(value, default=str))


def run_inputs(description: BenchDescription, trees: BenchTrees, context: dict, arm: str, cell: str, seed: int,
               hours: float | None = None) -> dict:
    """The key material of one run."""
    from .. import catalog
    from ..description.cells import run_spec
    from ..freeze import CATALOG_KINDS

    spec = run_spec(description, arm, cell, seed, hours)
    cell_spec = description.cells[cell]
    entries = {f"{kind}/{getattr(cell_spec, attr)}": catalog.entry_hash(kind, getattr(cell_spec, attr))
               for kind, attr in CATALOG_KINDS}
    return {**context, "arm_snapshot": trees.arms[arm].key, "catalog": dict(sorted(entries.items())),
            "spec": _json_value(dataclasses.asdict(spec))}


def run_key(inputs: dict) -> str:
    return sha256_json(inputs)[:KEY_LENGTH]


@dataclass(frozen=True)
class StoredRun:
    run_id: str            # <arm>/<cell>/seed_<n>
    arm: str
    cell: str
    seed: int
    key: str
    inputs: dict


class RunStore:
    """The store of one bench and the keys of the runs of one lot."""

    def __init__(self, root: Path, runs: list[StoredRun]) -> None:
        self.root = root
        self.runs = {r.run_id: r for r in runs}

    @classmethod
    def for_lot(cls, bench_runs: Path, description: BenchDescription, trees: BenchTrees,
                keys: list[tuple[str, str, int]], hours: float | None = None) -> "RunStore":
        context = key_context(description, trees)
        runs = []
        for arm, cell, seed in keys:
            inputs = run_inputs(description, trees, context, arm, cell, seed, hours)
            runs.append(StoredRun(f"{arm}/{cell}/seed_{seed}", arm, cell, int(seed), run_key(inputs), inputs))
        return cls(store_root(bench_runs), runs)

    def folder(self, run_id: str) -> Path:
        return self.root / self.runs[run_id].key

    def is_done(self, run_id: str) -> bool:
        return stored_run_done(self.folder(run_id), self.runs[run_id])

    def write_key(self, run_id: str, **extra) -> None:
        run = self.runs[run_id]
        folder = self.folder(run_id)
        folder.mkdir(parents=True, exist_ok=True)
        write_json_atomic(folder / KEY_FILE, {"key": run.key, "run": run.run_id, "inputs": run.inputs, **extra})

    def link(self, lot_dir: Path, run_id: str) -> Path:
        """The lot's link to the stored run (created or replaced; a real folder there is an error: migrate)."""
        run = self.runs[run_id]
        path = run_dir(lot_dir, run.arm, run.cell, run.seed)
        target = Path(os.path.relpath(self.folder(run_id), path.parent))
        if path.is_symlink():
            if Path(os.readlink(path)) == target:
                return path
        elif path.exists():
            raise StoreError(f"{path} is a run folder of the old layout: run 'vtbench migrate' first")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".link.tmp")
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        tmp.symlink_to(target, target_is_directory=True)
        os.replace(tmp, path)
        return path

    def write_index(self, lot_dir: Path, freeze_id: str | None) -> None:
        lot_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(lot_dir / INDEX_FILE, {"format": KEY_FORMAT, "freeze_id": freeze_id,
                                                 "runs": {rid: r.key for rid, r in self.runs.items()}})

    def prepare_lot(self, lot_dir: Path, freeze_id: str | None) -> list[str]:
        """Write the lot's index and link every run already done in the store; return their run ids."""
        self.write_index(lot_dir, freeze_id)
        done = []
        for rid in self.runs:
            if self.is_done(rid):
                self.link(lot_dir, rid)
                done.append(rid)
        return done


def stored_run_done(folder: Path, run: StoredRun) -> bool:
    if (not (folder / KEY_FILE).is_file() or not (folder / RECORD_FILE).is_file()
            or not (folder / TRACE_FILE).is_file() or (folder / ERROR_FILE).exists()):
        return False
    try:
        key = json.loads((folder / KEY_FILE).read_text(encoding="utf-8")).get("key")
        record = json.loads((folder / RECORD_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (key == run.key and record.get("spec") == run.inputs["spec"]
            and (record.get("arm_snapshot") or {}).get("key") == run.inputs["arm_snapshot"])


def lot_index_keys(lot_dir: Path) -> set[str]:
    path = lot_dir / INDEX_FILE
    if not path.is_file():
        return set()
    return set(json.loads(path.read_text(encoding="utf-8")).get("runs", {}).values())


# -- migration of a lot of the old layout ------------------------------------------------------------------------------
@dataclass
class MigrationResult:
    moved: list[dict] = dataclasses.field(default_factory=list)     # {"run", "key", "digest", "files", "done"}
    already: list[str] = dataclasses.field(default_factory=list)    # links already there
    absent: list[str] = dataclasses.field(default_factory=list)     # no folder (never run)


def migrate_lot(store: RunStore, lot_dir: Path, freeze_id: str) -> MigrationResult:
    """Move the run folders of ``lot_dir`` (old layout) into the store and link them; nothing is moved unless every
    folder passes the checks. The caller has checked that ``freeze_id`` is the bench's current freeze and that a
    fresh computation of the freeze equals it."""
    result = MigrationResult()
    plan = []
    problems = []
    for rid, run in store.runs.items():
        path = run_dir(lot_dir, run.arm, run.cell, run.seed)
        target = store.folder(rid)
        if path.is_symlink():
            result.already.append(rid)
            continue
        if not path.exists():
            if (target / KEY_FILE).is_file():        # moved by an interrupted migration: link it
                plan.append((rid, None, target))
            else:
                result.absent.append(rid)
            continue
        if not path.is_dir():
            problems.append(f"{rid}: {path} is not a folder")
            continue
        if target.exists():
            problems.append(f"{rid}: the store already holds {target}")
            continue
        record_path = path / RECORD_FILE
        if record_path.is_file():
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if record.get("freeze_id") != freeze_id:
                problems.append(f"{rid}: recorded under freeze {record.get('freeze_id')}, not {freeze_id}")
            if record.get("spec") != run.inputs["spec"]:
                problems.append(f"{rid}: the recorded run specification differs from the current one")
            if (record.get("arm_snapshot") or {}).get("key") != run.inputs["arm_snapshot"]:
                problems.append(f"{rid}: arm snapshot {(record.get('arm_snapshot') or {}).get('key')} is not "
                                f"{run.inputs['arm_snapshot']}")
        plan.append((rid, path, target))
    if problems:
        raise StoreError("nothing migrated:\n  " + "\n  ".join(problems))
    store.root.mkdir(parents=True, exist_ok=True)
    for rid, path, target in plan:
        if path is not None:
            before = tree_digest(path)
            os.rename(path, target)
            after = tree_digest(target)
            if before != after:
                raise StoreError(f"{rid}: content changed while moving ({before} -> {after})")
            store.write_key(rid, migrated_from={"lot": freeze_id, "run": rid})
            result.moved.append({"run": rid, "key": store.runs[rid].key, "digest": after[0], "files": after[1],
                                 "done": store.is_done(rid)})
        store.link(lot_dir, rid)
    store.write_index(lot_dir, freeze_id)
    return result
