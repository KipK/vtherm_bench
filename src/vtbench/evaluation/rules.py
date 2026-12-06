"""Rules of the evaluation grammar (``workflows/benchmarking.md`` of the algorithm repository).

Groups: a rule is judged per cell (the judged cells by default) and per value it names; a group value is the mean over
the seeds of the run values present; the noise floor of a group is the range of the reference arm over the seeds.

- ``no_worse``: the variant's group value is not worse than the reference's beyond a tolerance
  ``tol = max(tolerance.absolute, tolerance.floor_factor x floor)`` (defaults 0.01 and 2). The limit is
  ``reference + tol`` (``lower_is_better``) or ``reference - tol`` (``higher_is_better``); with a ``neutral`` value
  the limit is never stricter than it (``max(neutral, reference + tol)``, ``min(neutral, reference - tol)``). A group
  beyond its limit is a violation; it is gross when the variant is worse than the reference by more than
  ``gross_factor x tol``. The rule fails when more than ``max_violation_share`` of the judged groups violate it, or
  on any gross violation. A missing group value is a violation (``missing: violation``) or leaves the group not
  judged (``not_judged``); ``missing_run_value`` replaces a missing run value before averaging.
- ``gain``: the variant gains in a group when its value is below the reference by at least x
  (``below_reference_by``), above it by at least x (``above_reference_by``), or closer to zero
  (``closer_to_zero``); the rule is reached when it gains in at least ``share`` of the groups (1.0: every group).
- ``all_of``: passes when every member rule passes.

Undetermined (``evaluation.undetermined: floor``): a group whose value lies within the noise floor of its limit is
undetermined; a rule whose outcome would change if its undetermined groups went the other way is UNDETERMINED (add
seeds). ``none``: plain comparisons, no undetermined outcome.
"""

from __future__ import annotations

from typing import Any

from ..metrics.signals import mean_or_none, range_or_none
from .spec import EvaluationSpec, RuleSpec

PASS, FAIL, UNDETERMINED, NO_DATA = "PASS", "FAIL", "UNDETERMINED", "NO DATA"
REACHED, NOT_REACHED = "REACHED", "NOT REACHED"
ROW_PASS, ROW_VIOLATION, ROW_UNDETERMINED, ROW_NOT_JUDGED = "PASS", "VIOLATION", "UNDETERMINED", "NOT JUDGED"


class GroupValues:
    """Run values by (cell, arm, seed) and value name, and their group statistics."""

    def __init__(self, runs: list, seeds: list[int]) -> None:
        self.seeds = list(seeds)
        self.by_key = {(r.cell, r.arm, r.seed): r for r in runs}

    @staticmethod
    def run_value(run, value: str) -> Any:
        instance, _, name = value.partition(".")
        return run.metrics.get(instance, {}).get(name)

    def seed_values(self, cell: str, arm: str, value: str, missing_run_value: float | None = None) -> list:
        out = []
        for seed in self.seeds:
            run = self.by_key.get((cell, arm, seed))
            if run is None:
                out.append(None)
                continue
            v = self.run_value(run, value)
            if v is None and missing_run_value is not None:
                v = missing_run_value
            out.append(v)
        return out

    def stats(self, cell: str, arm: str, value: str, missing_run_value: float | None = None) -> dict:
        vals = self.seed_values(cell, arm, value, missing_run_value)
        return {"mean": mean_or_none(vals), "range": range_or_none(vals), "seeds": vals}

    def has(self, cell: str, arm: str) -> bool:
        return any((cell, arm, s) in self.by_key for s in self.seeds)


def _three_valued(dist: float, floor: float | None, undetermined: str) -> str:
    """Outcome of a group whose distance beyond its limit is ``dist`` (positive = beyond)."""
    if undetermined == "floor":
        fl = floor or 0.0
        if dist > fl:
            return ROW_VIOLATION
        if dist >= -fl and fl > 0.0:
            return ROW_UNDETERMINED
    return ROW_VIOLATION if dist > 0.0 else ROW_PASS


def _groups(rule: RuleSpec, cells: list[str]) -> list[tuple[str, str, str]]:
    """(group name, cell, value) of a rule, cell by cell then value by value."""
    single = len(rule.values) == 1
    return [(cell if single else f"{cell} | {value}", cell, value) for cell in (rule.cells or cells)
            for value in rule.values]


def count_status(rows: list[dict], share: float, gross: list | None = None) -> dict:
    judged = [r for r in rows if r["status"] != ROW_NOT_JUDGED]
    bad = [r["group"] for r in judged if r["status"] == ROW_VIOLATION]
    und = [r["group"] for r in judged if r["status"] == ROW_UNDETERMINED]
    limit = share * max(len(judged), 1)
    if not judged:
        status = NO_DATA
    elif len(bad) > limit or gross:
        status = FAIL
    elif len(bad) + len(und) > limit:
        status = UNDETERMINED
    else:
        status = PASS
    return {"status": status, "judged": len(judged), "violations": bad, "gross": list(gross or []),
            "undetermined": und, "max_violations": limit}


def no_worse(rule: RuleSpec, spec: EvaluationSpec, gv: GroupValues, cells: list[str], reference: str,
             variant: str) -> dict:
    rows = []
    for group, cell, value in _groups(rule, cells):
        if not (gv.has(cell, reference) and gv.has(cell, variant)):
            continue
        ref = gv.stats(cell, reference, value, rule.missing_run_value)
        var = gv.stats(cell, variant, value, rule.missing_run_value)
        r, v, floor = ref["mean"], var["mean"], ref["range"]
        row: dict[str, Any] = {"group": group, "cell": cell, "value": value, "reference": r, "variant": v,
                               "floor": floor}
        if r is None or v is None:
            row.update(status=ROW_VIOLATION if rule.missing == "violation" else ROW_NOT_JUDGED,
                       violation=rule.missing == "violation", gross=False)
            rows.append(row)
            continue
        tol = max(rule.tolerance_absolute, rule.tolerance_floor_factor * (floor or 0.0))
        if rule.direction == "lower_is_better":
            limit = r + tol if rule.neutral is None else max(rule.neutral, r + tol)
            beyond = v > limit
            dist, excess, margin = v - limit, v - r, limit - v
        else:
            limit = r - tol if rule.neutral is None else min(rule.neutral, r - tol)
            beyond = v < limit
            dist, excess, margin = limit - v, r - v, v - limit
        if spec.undetermined == "none":
            status = ROW_VIOLATION if beyond else ROW_PASS
        else:
            status = _three_valued(dist, floor, spec.undetermined)
        violation = status == ROW_VIOLATION
        gross = bool(violation and rule.gross_factor is not None and excess > rule.gross_factor * tol)
        row.update(tol=tol, limit=limit, margin=margin, difference=v - r, status=status, violation=violation,
                   gross=gross)
        rows.append(row)
    share = rule.max_violation_share if rule.max_violation_share is not None else spec.max_violation_share
    out = count_status(rows, share, [r["group"] for r in rows if r.get("gross")])
    out["rows"] = rows
    return out


def gain(rule: RuleSpec, spec: EvaluationSpec, gv: GroupValues, cells: list[str], reference: str,
         variant: str) -> dict:
    rows = []
    for group, cell, value in _groups(rule, cells):
        if not (gv.has(cell, reference) and gv.has(cell, variant)):
            continue
        ref = gv.stats(cell, reference, value)
        var = gv.stats(cell, variant, value)
        r, v, floor = ref["mean"], var["mean"], ref["range"]
        row: dict[str, Any] = {"group": group, "cell": cell, "value": value, "reference": r, "variant": v,
                               "floor": floor}
        if r is None or v is None:
            row.update(status="NO GAIN", gain=False)
            rows.append(row)
            continue
        if rule.condition == "below_reference_by":
            target, reached, margin = r - rule.gain_by, v <= r - rule.gain_by, (r - rule.gain_by) - v
        elif rule.condition == "above_reference_by":
            target, reached, margin = r + rule.gain_by, v >= r + rule.gain_by, v - (r + rule.gain_by)
        else:
            target, reached, margin = None, abs(v) < abs(r), abs(r) - abs(v)
        status = "GAIN" if reached else "NO GAIN"
        if spec.undetermined == "floor" and floor and -floor <= margin <= floor:
            status = "UNDETERMINED"
        row.update(target=target, margin=margin, status=status, gain=bool(reached))
        rows.append(row)
    gains = sum(1 for r in rows if r["status"] == "GAIN")
    und = sum(1 for r in rows if r["status"] == "UNDETERMINED")
    need = rule.share * len(rows)
    if not rows:
        status = NO_DATA
    elif gains >= need:
        status = REACHED
    elif gains + und >= need:
        status = UNDETERMINED
    else:
        status = NOT_REACHED
    return {"status": status, "gains": gains, "judged": len(rows), "needed": need,
            "undetermined": [r["group"] for r in rows if r["status"] == "UNDETERMINED"], "rows": rows}


def all_of(rule: RuleSpec, results: dict) -> dict:
    statuses = {name: results[name]["status"] for name in rule.rules}
    if all(s == PASS for s in statuses.values()):
        status = PASS
    elif any(s == FAIL for s in statuses.values()):
        status = FAIL
    else:
        status = UNDETERMINED
    return {"status": status, "rules": statuses, "failed": [n for n, s in statuses.items() if s == FAIL]}


def evaluate_rules(spec: EvaluationSpec, gv: GroupValues, cells: list[str], reference: str, variant: str) -> dict:
    results: dict[str, dict] = {}
    for rule in spec.rules.values():
        if rule.kind == "no_worse":
            results[rule.name] = no_worse(rule, spec, gv, cells, reference, variant)
        elif rule.kind == "gain":
            results[rule.name] = gain(rule, spec, gv, cells, reference, variant)
    for rule in spec.rules.values():
        if rule.kind == "all_of":
            results[rule.name] = all_of(rule, results)
    for rule in spec.rules.values():
        results[rule.name] = {"kind": rule.kind, "role": rule.role, **results[rule.name]}
    return results


def verdict(spec: EvaluationSpec, results: dict, validity_ok: bool, precondition_ok: bool) -> str:
    """INVALID (validity), NO VERDICT (precondition), REJECTED (a guard fails), UNDETERMINED (a guard or a gain is
    undetermined), ADOPT (every gain reached) or NO GAIN."""
    if not validity_ok:
        return "INVALID (validity)"
    if not precondition_ok:
        return "NO VERDICT (precondition not met)"
    guards = [r.name for r in spec.rules.values() if r.role == "guard"]
    gains = [r.name for r in spec.rules.values() if r.role == "gain"]
    failed = [n for n in guards if results[n]["status"] == FAIL]
    if failed:
        return f"REJECTED ({', '.join(failed)})"
    unsure = [n for n in guards if results[n]["status"] in (UNDETERMINED, NO_DATA)]
    unsure += [n for n in gains if results[n]["status"] in (UNDETERMINED, NO_DATA)]
    if unsure:
        return f"UNDETERMINED ({', '.join(unsure)})"
    missed = [n for n in gains if results[n]["status"] != REACHED]
    if missed:
        return f"NO GAIN ({', '.join(missed)} not reached)"
    return "ADOPT (all rules pass)"
