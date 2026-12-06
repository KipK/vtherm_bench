"""The evaluation sections of a bench description, parsed and checked.

```yaml
reported_cells: [cell, ...]          # cells never judged by default (slow sensors, COOL); HEAT cells judged otherwise
metrics:                              # metric instances: name -> library or bench function and its parameters
  b_accuracy: {function: model_accuracy, params: {parameter: b, from_h: 150, to_h: 288}}
tables:                               # bench tables (functions of the bench's metrics.py): name -> parameters
  passive_window_ratios: {params: {...}}
validity:                             # rule A: the lot is valid only if every item holds
  record_values: {arm: {record path: expected value}}       # read back from each run record
  identical_until:                    # every variant run equals its reference run until its first event
    event: {channel: b_windows_dropped, above: 0}
    ignore_channels: [...]
rules:                                # name -> rule (see vtbench.evaluation.rules); order = order of the reports
  rel_b_no_worse: {kind: no_worse, value: b_accuracy.abs_rel_mean}
precondition:                         # the scenario reproduces what the bench is about; else no verdict
  - {kind: reference_value, value: b_accuracy.rel_mean, at_most: -0.05, in: any}
  - {kind: table, table: passive_window_ratios, check: late_ok}
evaluation:
  max_violation_share: 0.10           # a no-worse rule fails when more groups than this share violate it
  undetermined: floor                 # floor: a value within the noise floor of its limit is undetermined; none
```

A value is ``<metric instance>.<value name>``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..description import BenchDescription, DescriptionError
from ..metrics import LIBRARY, Registry, load_bench_module

RULE_KINDS = ("no_worse", "gain", "all_of")
ROLES = ("guard", "gain", "reported", "part")
DIRECTIONS = ("lower_is_better", "higher_is_better")
UNDETERMINED_MODES = ("floor", "none")


@dataclass(frozen=True)
class MetricInstance:
    name: str
    function: str
    params: dict


@dataclass(frozen=True)
class RuleSpec:
    name: str
    kind: str
    role: str
    values: tuple[str, ...] = ()
    cells: tuple[str, ...] | None = None
    direction: str = "lower_is_better"
    tolerance_absolute: float = 0.01
    tolerance_floor_factor: float = 2.0
    neutral: float | None = None
    gross_factor: float | None = None
    missing: str = "violation"
    missing_run_value: float | None = None
    max_violation_share: float | None = None
    condition: str = "below_reference_by"
    gain_by: float = 0.0
    share: float = 0.5
    rules: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class EvaluationSpec:
    metrics: dict[str, MetricInstance]
    tables: dict[str, dict]
    rules: dict[str, RuleSpec]
    precondition: list[dict]
    record_values: dict[str, dict]
    identity: dict | None
    reported_cells: tuple[str, ...]
    max_violation_share: float = 0.10
    undetermined: str = "floor"
    registry: Registry = field(default_factory=Registry)
    # Reference values of the bench per cell (``references.json``, ``vtbench reference``): channels ``reference.*``.
    references: dict[str, dict] = field(default_factory=dict)

    def judged_cells(self, description: BenchDescription) -> list[str]:
        return [c for c, spec in description.cells.items()
                if c not in self.reported_cells and spec.mode == "HEAT"]


def _keys(where: str, data: Any, required: set[str], optional: set[str]) -> dict:
    if not isinstance(data, dict):
        raise DescriptionError(f"{where}: expected a mapping")
    missing = required - set(data)
    unknown = set(data) - required - optional
    if missing or unknown:
        raise DescriptionError(f"{where}: " + "; ".join(
            x for x in (f"missing keys {sorted(missing)}" if missing else "",
                        f"unknown keys {sorted(unknown)}" if unknown else "") if x))
    return data


def _number(where: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DescriptionError(f"{where}: expected a number")
    return float(value)


def _value_names(where: str, spec: dict, metrics: dict[str, MetricInstance]) -> tuple[str, ...]:
    if ("value" in spec) == ("values" in spec):
        raise DescriptionError(f"{where}: give either value or values")
    values = [spec["value"]] if "value" in spec else spec["values"]
    if not isinstance(values, list) or not values:
        raise DescriptionError(f"{where}.values: expected a non-empty list")
    for v in values:
        instance = str(v).partition(".")[0]
        if "." not in str(v) or instance not in metrics:
            raise DescriptionError(f"{where}: value '{v}' is not <metric instance>.<value name> of a declared metric")
    return tuple(str(v) for v in values)


def _rule(name: str, data: Any, metrics: dict[str, MetricInstance], cells: set[str]) -> RuleSpec:
    where = f"rules.{name}"
    if not isinstance(data, dict) or data.get("kind") not in RULE_KINDS:
        raise DescriptionError(f"{where}.kind: one of {list(RULE_KINDS)}")
    kind = data["kind"]
    common = {"kind", "role", "cells", "note"}
    if kind == "no_worse":
        spec = _keys(where, data, {"kind"}, common | {"value", "values", "direction", "tolerance", "neutral",
                                                     "gross_factor", "missing", "missing_run_value",
                                                     "max_violation_share"})
        role_default = "guard"
    elif kind == "gain":
        spec = _keys(where, data, {"kind", "condition"}, common | {"value", "values", "share"})
        role_default = "gain"
    else:
        spec = _keys(where, data, {"kind", "rules"}, {"kind", "role", "note"})
        role_default = "guard"
    role = str(spec.get("role", role_default))
    if role not in ROLES:
        raise DescriptionError(f"{where}.role: one of {list(ROLES)}")
    rule_cells = spec.get("cells")
    if rule_cells is not None:
        unknown = set(rule_cells) - cells
        if unknown:
            raise DescriptionError(f"{where}.cells: unknown cells {sorted(unknown)}")
        rule_cells = tuple(rule_cells)
    kw: dict[str, Any] = {"name": name, "kind": kind, "role": role, "cells": rule_cells,
                          "note": str(spec.get("note", ""))}
    if kind == "all_of":
        if not isinstance(spec["rules"], list) or not spec["rules"]:
            raise DescriptionError(f"{where}.rules: expected a non-empty list of rule names")
        kw["rules"] = tuple(str(r) for r in spec["rules"])
        return RuleSpec(**kw)
    kw["values"] = _value_names(where, spec, metrics)
    if kind == "no_worse":
        direction = str(spec.get("direction", "lower_is_better"))
        if direction not in DIRECTIONS:
            raise DescriptionError(f"{where}.direction: one of {list(DIRECTIONS)}")
        tol = _keys(f"{where}.tolerance", spec.get("tolerance") or {}, set(), {"absolute", "floor_factor"})
        kw.update(direction=direction,
                  tolerance_absolute=_number(f"{where}.tolerance.absolute", tol.get("absolute", 0.01)),
                  tolerance_floor_factor=_number(f"{where}.tolerance.floor_factor", tol.get("floor_factor", 2.0)))
        if spec.get("neutral") is not None:
            kw["neutral"] = _number(f"{where}.neutral", spec["neutral"])
        if spec.get("gross_factor") is not None:
            kw["gross_factor"] = _number(f"{where}.gross_factor", spec["gross_factor"])
        missing = str(spec.get("missing", "violation"))
        if missing not in ("violation", "not_judged"):
            raise DescriptionError(f"{where}.missing: violation or not_judged")
        kw["missing"] = missing
        if spec.get("missing_run_value") is not None:
            kw["missing_run_value"] = _number(f"{where}.missing_run_value", spec["missing_run_value"])
        if spec.get("max_violation_share") is not None:
            kw["max_violation_share"] = _number(f"{where}.max_violation_share", spec["max_violation_share"])
    else:
        cond = spec["condition"]
        if cond == "closer_to_zero":
            kw["condition"] = "closer_to_zero"
        elif isinstance(cond, dict) and len(cond) == 1 and next(iter(cond)) in ("below_reference_by",
                                                                                 "above_reference_by"):
            key = next(iter(cond))
            kw.update(condition=key, gain_by=_number(f"{where}.condition.{key}", cond[key]))
        else:
            raise DescriptionError(f"{where}.condition: closer_to_zero, {{below_reference_by: x}} or "
                                   f"{{above_reference_by: x}}")
        kw["share"] = _number(f"{where}.share", spec.get("share", 0.5))
    return RuleSpec(**kw)


def _precondition(i: int, data: Any, metrics: dict, tables: dict, cells: set[str]) -> dict:
    where = f"precondition[{i}]"
    if not isinstance(data, dict) or data.get("kind") not in ("reference_value", "table"):
        raise DescriptionError(f"{where}.kind: reference_value or table")
    if data["kind"] == "table":
        spec = _keys(where, data, {"kind", "table", "check"}, {"note"})
        if spec["table"] not in tables:
            raise DescriptionError(f"{where}.table: '{spec['table']}' is not a declared table")
        return dict(spec)
    spec = _keys(where, data, {"kind", "value"}, {"at_most", "at_least", "in", "cells", "note"})
    _value_names(where, {"value": spec["value"]}, metrics)
    if ("at_most" in spec) == ("at_least" in spec):
        raise DescriptionError(f"{where}: give either at_most or at_least")
    for key in ("at_most", "at_least"):
        if key in spec:
            _number(f"{where}.{key}", spec[key])
    if spec.get("in", "all") not in ("any", "all"):
        raise DescriptionError(f"{where}.in: any or all")
    if spec.get("cells") is not None and set(spec["cells"]) - cells:
        raise DescriptionError(f"{where}.cells: unknown cells")
    return dict(spec)


def parse_evaluation(description: BenchDescription) -> EvaluationSpec:
    data = description.evaluation_data
    registry = LIBRARY
    if description.bench_metrics_file is not None:
        try:
            registry = LIBRARY.merged(load_bench_module(description.bench_metrics_file))
        except (ImportError, SyntaxError, ValueError) as err:
            raise DescriptionError(f"{description.bench_metrics_file}: {err}") from err
    cells = set(description.cells)
    reported = data.get("reported_cells") or []
    if not isinstance(reported, list) or set(reported) - cells:
        raise DescriptionError("reported_cells: expected a list of cells of the bench")
    metrics: dict[str, MetricInstance] = {}
    for name, item in (data.get("metrics") or {}).items():
        spec = _keys(f"metrics.{name}", item, {"function"}, {"params", "note"})
        if spec["function"] not in registry.metrics:
            raise DescriptionError(f"metrics.{name}.function: unknown metric '{spec['function']}' "
                                   f"(known: {sorted(registry.metrics)})")
        params = spec.get("params") or {}
        if not isinstance(params, dict):
            raise DescriptionError(f"metrics.{name}.params: expected a mapping")
        metrics[str(name)] = MetricInstance(str(name), str(spec["function"]), dict(params))
    tables: dict[str, dict] = {}
    for name, item in (data.get("tables") or {}).items():
        spec = _keys(f"tables.{name}", item or {}, set(), {"params", "note"})
        if name not in registry.tables:
            raise DescriptionError(f"tables.{name}: no such table in the library or the bench's metrics.py")
        tables[str(name)] = dict(spec.get("params") or {})
    rules: dict[str, RuleSpec] = {}
    for name, item in (data.get("rules") or {}).items():
        rules[str(name)] = _rule(str(name), item, metrics, cells)
    for rule in rules.values():
        for member in rule.rules:
            if member not in rules:
                raise DescriptionError(f"rules.{rule.name}.rules: unknown rule '{member}'")
            if rules[member].kind == "all_of":
                raise DescriptionError(f"rules.{rule.name}: an all_of rule cannot hold another all_of rule")
    pre = data.get("precondition") or []
    if not isinstance(pre, list):
        raise DescriptionError("precondition: expected a list")
    precondition = [_precondition(i, x, metrics, tables, cells) for i, x in enumerate(pre)]
    validity = _keys("validity", data.get("validity") or {}, set(), {"record_values", "identical_until"})
    record_values = validity.get("record_values") or {}
    if not isinstance(record_values, dict) or set(record_values) - set(description.arms):
        raise DescriptionError("validity.record_values: expected a mapping arm -> {record path: value}")
    identity = None
    if validity.get("identical_until") is not None:
        identity = _keys("validity.identical_until", validity["identical_until"], {"event"}, {"ignore_channels"})
        _keys("validity.identical_until.event", identity["event"], {"channel", "above"}, set())
    ev = _keys("evaluation", data.get("evaluation") or {}, set(), {"max_violation_share", "undetermined"})
    undetermined = str(ev.get("undetermined", "floor"))
    if undetermined not in UNDETERMINED_MODES:
        raise DescriptionError(f"evaluation.undetermined: one of {list(UNDETERMINED_MODES)}")
    return EvaluationSpec(
        metrics=metrics, tables=tables, rules=rules, precondition=precondition,
        record_values={a: dict(v or {}) for a, v in record_values.items()}, identity=identity,
        reported_cells=tuple(reported),
        max_violation_share=_number("evaluation.max_violation_share", ev.get("max_violation_share", 0.10)),
        undetermined=undetermined, registry=registry, references=_references(description))


def _references(description: BenchDescription) -> dict[str, dict]:
    from ..reference import cell_reference_values

    return cell_reference_values(description.folder)
