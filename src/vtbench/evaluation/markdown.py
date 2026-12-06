"""``eval.md``: the evaluation as Markdown tables (generic; bench tables may bring their own rendering)."""

from __future__ import annotations

import json
from typing import Any

from .spec import EvaluationSpec


def fmt(x: Any, nd: int = 4) -> str:
    if x is None:
        return "-"
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def _rule_summary(name: str, res: dict) -> str:
    kind = res["kind"]
    if kind == "gain":
        detail = f"{res['gains']}/{res['judged']} groups (needed {res['needed']:g})"
    elif kind == "all_of":
        detail = ", ".join(f"{k} {v}" for k, v in res["rules"].items())
    else:
        detail = f"{len(res['violations'])} violations of {res['judged']} (allowed {res['max_violations']:g})"
        if res["gross"]:
            detail += f", gross {res['gross']}"
        if res["undetermined"]:
            detail += f", undetermined {res['undetermined']}"
    return f"| {name} | {kind} | {res['role']} | {res['status']} | {detail} |"


def to_markdown(result: dict, spec: EvaluationSpec) -> str:
    ref = result["reference_arm"]
    lines = [f"# Evaluation of {result['bench']}", "",
             f"Freeze {result['freeze_id']} (evaluation {result['evaluation_id']}), "
             f"freeze checked: {result['freeze_checked']}. Reference arm: {ref}. Seeds: {result['seeds']}. "
             f"Judged cells: {', '.join(result['judged_cells']) or '-'}; reported only: "
             f"{', '.join(result['reported_cells']) or '-'}.", "", "## Verdicts", "", "| Variant | Verdict |",
             "|---|---|"]
    lines += [f"| {v} | **{text}** |" for v, text in result["verdicts"].items()]
    valid = result["validity"]
    lines += ["", f"## Validity: {valid['status']}", "",
              f"{valid['runs']} runs of {valid['expected']}. Issues: {'; '.join(valid['issues']) or 'none'}."]
    if valid["identity"]:
        lines += ["", "| Run | first divergence (h) | first event (h) | ok |", "|---|---|---|---|"]
        lines += [f"| {r['run']} | {fmt(r['first_divergence_h'], 3)} | {fmt(r['first_event_h'], 3)} | {r['ok']} |"
                  for r in valid["identity"]]
    pre = result["precondition"]
    lines += ["", f"## Precondition: {pre['status']}", ""]
    for item in pre["items"]:
        if item["kind"] == "table":
            lines.append(f"- table {item['table']}: {item['check']} = {item['ok']}")
        else:
            bound = f"<= {item['at_most']}" if "at_most" in item else f">= {item['at_least']}"
            per = ", ".join(f"{c} {fmt(v)}" for c, v in item["per_group"].items())
            lines.append(f"- {ref} {item['value']} {bound} in {item.get('in', 'all')} cell(s): {item['ok']} ({per})")
    for variant, rules in result["rules"].items():
        lines += ["", f"## Rules: {variant} against {ref}", "", "| Rule | Kind | Role | Status | Detail |",
                  "|---|---|---|---|---|"]
        lines += [_rule_summary(name, res) for name, res in rules.items()]
        lines += ["", "| Rule | Group | reference | variant | floor | tol | limit | status |", "|---|---|---|---|---|---|---|---|"]
        for name, res in rules.items():
            for row in res.get("rows", []):
                lines.append(f"| {name} | {row['group']} | {fmt(row['reference'])} | {fmt(row['variant'])} | "
                             f"{fmt(row['floor'])} | {fmt(row.get('tol'))} | {fmt(row.get('limit', row.get('target')))} | "
                             f"{row['status']} |")
    lines += ["", "## Group values (mean over the seeds; floor = range of the reference arm)", ""]
    arms = [ref] + result["variants"]
    lines += ["| Value | Cell | " + " | ".join(arms) + " | floor |", "|---|---|" + "---|" * (len(arms) + 1)]
    for cell, values in result["groups"].items():
        for value, by_arm in values.items():
            lines.append(f"| {value} | {cell} | " + " | ".join(fmt(by_arm.get(a, {}).get("mean")) for a in arms)
                         + f" | {fmt(by_arm.get(ref, {}).get('range'))} |")
    for name, table in result["tables"].items():
        lines += ["", f"## Table {name}", ""]
        func = spec.registry.tables[name]
        if func.markdown is not None:
            lines += func.markdown(table)
        else:
            lines += ["```json", json.dumps(table, indent=1, default=str)[:20000], "```"]
    if result["failed_runs"]:
        lines += ["", "## Failed runs", ""] + [f"- {f['run']}: {f['error'][-300:]}" for f in result["failed_runs"]]
    return "\n".join(lines) + "\n"
