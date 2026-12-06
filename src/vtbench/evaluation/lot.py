"""Run data of a lot (or a pilot): loading, per-run metrics, validity checks."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..description import BenchDescription
from ..metrics import RunData
from .spec import EvaluationSpec

HOUR_S = 3600.0
RECORD_FILE, TRACE_FILE, METRICS_FILE, ERROR_FILE = "record.json", "trace.npz", "metrics.json", "error.json"
FLOAT_TOLERANCE = 1e-12          # record values read back: floats equal within this


def run_dir(lot_dir: Path, arm: str, cell: str, seed: int) -> Path:
    return lot_dir / arm / cell / f"seed_{seed}"


def compute_run_metrics(run: RunData, spec: EvaluationSpec) -> dict[str, dict]:
    """Every metric instance of the bench on one run, in declaration order (a later one may read an earlier one).
    The run reads the reference values of its cell (``reference.*`` channels)."""
    run.references = dict(spec.references.get(run.cell, {}))
    out: dict[str, dict] = {}
    for instance in spec.metrics.values():
        function = spec.registry.metrics[instance.function]
        run.require(function.requires(instance.params))
        values = function.func(run, **instance.params)
        out[instance.name] = values
        run.metrics[instance.name] = values
    return out


def _json_default(value: Any):
    if isinstance(value, (np.floating, np.integer, np.bool_)):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, tuple):
        return list(value)
    raise TypeError(f"not serialisable: {type(value).__name__}")


def write_json_atomic(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, default=_json_default)
    os.replace(tmp, path)


def write_run_metrics(directory: Path, evaluation_id: str | None, metrics: dict) -> None:
    write_json_atomic(directory / METRICS_FILE, {"evaluation_id": evaluation_id, "metrics": metrics})


@dataclass
class LotRuns:
    runs: list[RunData] = field(default_factory=list)       # canonical order: arms, seeds, cells
    failed: list[dict] = field(default_factory=list)        # {"run", "error"}
    missing: list[str] = field(default_factory=list)
    recomputed: int = 0


def load_lot(description: BenchDescription, spec: EvaluationSpec, lot_dir: Path, *, evaluation_id: str | None,
             calc_states: dict, keys: list[tuple[str, str, int]] | None = None, recompute: bool = False) -> LotRuns:
    """Load every run of the lot with its metric values. Metrics recorded under another evaluation id (or none) are
    computed again from the traces and written back. The traces are released after the metrics: the runs keep their
    record and metric values only."""
    out = LotRuns()
    for arm, cell, seed in keys if keys is not None else description.run_keys():
        d = run_dir(lot_dir, arm, cell, seed)
        rid = f"{arm}/{cell}/seed_{seed}"
        if (d / ERROR_FILE).is_file():
            err = json.loads((d / ERROR_FILE).read_text(encoding="utf-8"))
            out.failed.append({"run": rid, "error": str(err.get("error", ""))[-2000:]})
        elif (d / RECORD_FILE).is_file() and (d / TRACE_FILE).is_file():
            run = RunData.load(d, calc_states=calc_states)
            stored = None
            if not recompute and (d / METRICS_FILE).is_file():
                stored = json.loads((d / METRICS_FILE).read_text(encoding="utf-8"))
            if stored is not None and stored.get("evaluation_id") == evaluation_id and evaluation_id is not None:
                run.metrics = stored["metrics"]
            else:
                metrics = compute_run_metrics(run, spec)
                write_run_metrics(d, evaluation_id, metrics)
                run.metrics = json.loads(json.dumps(metrics, default=_json_default))
                out.recomputed += 1
            run.arrays = {}
            run._cache.clear()
            out.runs.append(run)
        else:
            out.missing.append(rid)
    return out


# -- validity ----------------------------------------------------------------------------------------------------------
def _get(record: dict, path: str) -> Any:
    data: Any = record
    for part in path.split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        else:
            raise KeyError(path)
    return data


def _same(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool) or expected is None or actual is None:
        return actual is expected or actual == expected and type(actual) is type(expected)
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return math.isfinite(actual) and abs(float(actual) - float(expected)) <= FLOAT_TOLERANCE
    return actual == expected


def _calc_table(lot_dir: Path, rid: str) -> tuple[list[str], np.ndarray]:
    arm, cell, seed = rid.split("/")
    with np.load(lot_dir / arm / cell / seed / TRACE_FILE) as npz:
        return [str(x) for x in npz["calc_fields"].tolist()], npz["calc"]


def identity_rows(description: BenchDescription, spec: EvaluationSpec, lot: LotRuns, lot_dir: Path) -> tuple[list, list]:
    """Every variant run equal to the reference run of its cell and seed (every calculation channel but the ignored
    ones, NaN equal to NaN) until its first event (first calculation where the event channel exceeds its threshold)."""
    ident = spec.identity
    issues: list[str] = []
    rows: list[dict] = []
    if ident is None:
        return issues, rows
    ignore = set(ident.get("ignore_channels") or [])
    event_channel, above = str(ident["event"]["channel"]), float(ident["event"]["above"])
    present = {r.run_id for r in lot.runs}
    ref = description.reference_arm
    for arm in description.arms:
        if arm == ref:
            continue
        for cell in description.cells:
            for seed in description.seeds:
                rid, rid_ref = f"{arm}/{cell}/seed_{seed}", f"{ref}/{cell}/seed_{seed}"
                if rid not in present:
                    continue
                if rid_ref not in present:
                    issues.append(f"{rid}: no {ref} run to compare")
                    continue
                fields_ref, calc_ref = _calc_table(lot_dir, rid_ref)
                fields_var, calc_var = _calc_table(lot_dir, rid)
                n = min(len(calc_ref), len(calc_var))
                same = np.ones(n, bool)
                for j, name in enumerate(fields_ref):
                    if name in ignore:
                        continue
                    x, y = calc_ref[:n, j], calc_var[:n, fields_var.index(name)]
                    same &= (x == y) | (np.isnan(x) & np.isnan(y))
                div = int(np.argmin(same)) if not same.all() else None
                t_ref, t_var = calc_ref[:, fields_ref.index("t")], calc_var[:, fields_var.index("t")]
                trig_idx = np.flatnonzero(calc_var[:, fields_var.index(event_channel)] > above)
                trig = int(trig_idx[0]) if len(trig_idx) else None
                ok = div is None or (trig is not None and div >= trig)
                if len(calc_ref) != len(calc_var) and div is None:
                    ok = trig is not None
                rows.append({"run": rid, "first_divergence_h": None if div is None else float(t_ref[div] / HOUR_S),
                             "first_event_h": None if trig is None else float(t_var[trig] / HOUR_S), "ok": bool(ok)})
                if not ok:
                    issues.append(f"{rid}: differs from {rid_ref} at "
                                  f"{None if div is None else round(float(t_ref[div] / HOUR_S), 3)} h, before its first "
                                  f"event ({None if trig is None else round(float(t_var[trig] / HOUR_S), 3)} h)")
    return issues, rows


def validity(description: BenchDescription, spec: EvaluationSpec, lot: LotRuns, lot_dir: Path,
             freeze: dict | None) -> dict:
    """Rule A: every run present without error, imports from the arm snapshot of the freeze, record values read back
    as declared, identity of the variants until their declared event."""
    issues: list[str] = []
    expected = len(description.run_keys())
    if lot.failed:
        issues.append(f"failed runs: {[f['run'] for f in lot.failed]}")
    if lot.missing:
        issues.append(f"missing runs: {lot.missing}")
    if len(lot.runs) != expected:
        issues.append(f"{len(lot.runs)} runs present, {expected} expected")
    arm_keys = {a: s["key"] for a, s in ((freeze or {}).get("record", {}).get("runs", {}).get("arms", {})).items()}
    for run in lot.runs:
        imports = run.record.get("imports")
        if imports is None:
            issues.append(f"{run.run_id}: no import record")
        elif imports.get("outside"):
            issues.append(f"{run.run_id}: modules outside the arm and dependency snapshots: {imports['outside'][:3]}")
        snapshot = (run.record.get("arm_snapshot") or {}).get("key")
        if arm_keys and snapshot != arm_keys.get(run.arm):
            issues.append(f"{run.run_id}: arm snapshot {snapshot} is not the frozen one {arm_keys.get(run.arm)}")
        for path, want in spec.record_values.get(run.arm, {}).items():
            try:
                got = _get(run.record, path)
            except KeyError:
                issues.append(f"{run.run_id}: {path} not recorded")
                continue
            if not _same(got, want):
                issues.append(f"{run.run_id}: {path} = {got!r}, expected {want!r}")
    id_issues, id_rows = identity_rows(description, spec, lot, lot_dir)
    issues += id_issues
    return {"status": "PASS" if not issues else "FAIL", "issues": issues[:30], "issue_count": len(issues),
            "runs": len(lot.runs), "expected": expected, "identity": id_rows}
