"""Evaluation of a lot: group values, validity, bench tables, precondition, rules and verdict per variant.

Writes ``results/eval.json`` and ``results/eval.md`` in the bench folder. The grammar of the rules is in
``rules.py``; the description sections in ``spec.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..description import BenchDescription
from ..metrics import TableContext
from .lot import LotRuns, load_lot, validity, write_json_atomic
from .markdown import to_markdown
from .rules import PASS, GroupValues, evaluate_rules, verdict
from .spec import EvaluationSpec, parse_evaluation

__all__ = ["EvaluationSpec", "evaluate", "load_lot", "parse_evaluation", "write_results"]


def _scalar(v: Any) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))


def group_table(description: BenchDescription, spec: EvaluationSpec, gv: GroupValues, runs: list) -> dict:
    """{cell: {value: {arm: {mean, range, seeds}}}} for every numeric value of every metric instance."""
    values: list[str] = []
    for instance in spec.metrics:
        names: list[str] = []
        for run in runs:
            for name, v in run.metrics.get(instance, {}).items():
                if name not in names and _scalar(v):
                    names.append(name)
        for name in names:
            if all(_scalar(GroupValues.run_value(r, f"{instance}.{name}")) for r in runs):
                values.append(f"{instance}.{name}")
    out: dict = {}
    for cell in description.cells:
        row: dict = {}
        for value in values:
            row[value] = {arm: gv.stats(cell, arm, value) for arm in description.arms if gv.has(cell, arm)}
        out[cell] = row
    return out


def _precondition(spec: EvaluationSpec, groups: dict, tables: dict, judged: list[str], reference: str) -> dict:
    items = []
    for item in spec.precondition:
        if item["kind"] == "table":
            ok = tables.get(item["table"], {}).get(item["check"]) is True
            items.append({**item, "ok": ok})
            continue
        cells = item.get("cells") or judged
        per = {c: groups[c][item["value"]].get(reference, {}).get("mean") for c in cells}
        if "at_most" in item:
            hits = [v is not None and v <= item["at_most"] for v in per.values()]
        else:
            hits = [v is not None and v >= item["at_least"] for v in per.values()]
        ok = any(hits) if item.get("in", "all") == "any" else all(hits)
        items.append({**item, "per_group": per, "ok": bool(ok)})
    return {"status": PASS if all(i["ok"] for i in items) else "FAIL", "items": items}


def evaluate(description: BenchDescription, spec: EvaluationSpec, lot: LotRuns, lot_dir: Path,
             freeze: dict | None, *, freeze_checked: bool) -> dict:
    reference = description.reference_arm
    variants = [a for a in description.arms if a != reference]
    judged = spec.judged_cells(description)
    gv = GroupValues(lot.runs, list(description.seeds))
    groups = group_table(description, spec, gv, lot.runs)
    valid = validity(description, spec, lot, lot_dir, freeze)
    context = TableContext(runs=lot.runs, arms=list(description.arms), cells=list(description.cells),
                           seeds=list(description.seeds), reference_arm=reference, groups=groups)
    tables = {name: spec.registry.tables[name].func(context, **params) for name, params in spec.tables.items()}
    pre = _precondition(spec, groups, tables, judged, reference)
    rules, verdicts = {}, {}
    for variant in variants:
        rules[variant] = evaluate_rules(spec, gv, judged, reference, variant)
        verdicts[variant] = verdict(spec, rules[variant], valid["status"] == PASS, pre["status"] == PASS)
    return {
        "bench": description.name,
        "freeze_id": (freeze or {}).get("freeze_id"),
        "evaluation_id": (freeze or {}).get("evaluation_id"),
        "freeze_checked": freeze_checked,
        "runs_dir": str(lot_dir),
        "reference_arm": reference,
        "variants": variants,
        "judged_cells": judged,
        "reported_cells": [c for c in description.cells if c not in judged],
        "seeds": list(description.seeds),
        "verdicts": verdicts,
        "validity": valid,
        "precondition": pre,
        "rules": rules,
        "groups": groups,
        "tables": tables,
        "failed_runs": lot.failed,
    }


def write_results(result: dict, out_dir: Path, spec: EvaluationSpec) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out_dir / "eval.json", out_dir / "eval.md"
    write_json_atomic(json_path, result)
    tmp = md_path.with_name(md_path.name + ".tmp")
    tmp.write_text(to_markdown(result, spec), encoding="utf-8")
    tmp.replace(md_path)
    return json_path, md_path
