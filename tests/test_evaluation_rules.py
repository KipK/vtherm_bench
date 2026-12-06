"""Rule grammar, verdict and description of the evaluation, on hand-made run values."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from vtbench.description import DescriptionError, load_description
from vtbench.evaluation.rules import GroupValues, evaluate_rules, verdict
from vtbench.evaluation.spec import parse_evaluation

SEEDS = [1, 2, 3]


@dataclass
class FakeRun:
    arm: str
    cell: str
    seed: int
    metrics: dict = field(default_factory=dict)


def runs(values: dict) -> list[FakeRun]:
    """values: {(arm, cell): {value name: [per seed]}} -> runs with metric instance 'm'."""
    out = []
    for (arm, cell), by_name in values.items():
        for i, seed in enumerate(SEEDS):
            out.append(FakeRun(arm, cell, seed, {"m": {k: v[i] for k, v in by_name.items()}}))
    return out


BENCH = """\
name: rules_demo
question: q
algorithm: smartpi
source: demo
reference_arm: ref
arms:
  ref: {ref: main}
  var: {ref: main}
seeds: [1, 2, 3]
cells:
  warm: &c
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
  cold: {<<: *c, outdoor: {constant_c: 2.0}}
metrics:
  m: {function: b_episode_counters}
"""


def spec_with(tmp_path: Path, extra: str):
    (tmp_path / "bench.yaml").write_text(BENCH + extra)
    description = load_description(tmp_path)
    return description, parse_evaluation(description)


def test_no_worse_tolerance_neutral_and_gross(tmp_path):
    _, spec = spec_with(tmp_path, """\
rules:
  err: {kind: no_worse, value: m.err}
  over: {kind: no_worse, value: m.over, tolerance: {absolute: 0.10}, neutral: 0.15, gross_factor: 2.0}
evaluation: {undetermined: none}
""")
    gv = GroupValues(runs({
        ("ref", "warm"): {"err": [0.10, 0.12, 0.11], "over": [0.01, 0.02, 0.03]},
        ("var", "warm"): {"err": [0.14, 0.14, 0.14], "over": [0.14, 0.14, 0.14]},
        ("ref", "cold"): {"err": [0.10, 0.10, 0.10], "over": [0.10, 0.10, 0.10]},
        ("var", "cold"): {"err": [0.105, 0.105, 0.105], "over": [0.60, 0.60, 0.60]},
    }), SEEDS)
    res = evaluate_rules(spec, gv, ["warm", "cold"], "ref", "var")
    warm, cold = res["err"]["rows"]
    # floor of warm = 0.02 -> tol 0.04 -> limit 0.15: 0.14 within; cold floor 0 -> tol 0.01, 0.105 within
    assert warm["tol"] == pytest.approx(0.04) and warm["status"] == "PASS" and cold["status"] == "PASS"
    assert res["err"]["status"] == "PASS"
    over_warm, over_cold = res["over"]["rows"]
    assert over_warm["limit"] == 0.15 and over_warm["status"] == "PASS"            # inside the neutral zone
    assert over_cold["status"] == "VIOLATION" and over_cold["gross"]               # 0.5 above with tol 0.10
    assert res["over"]["status"] == "FAIL" and res["over"]["gross"] == ["cold"]


def test_undetermined_within_the_floor(tmp_path):
    _, spec = spec_with(tmp_path, "rules:\n  err: {kind: no_worse, value: m.err}\n")
    gv = GroupValues(runs({("ref", "warm"): {"err": [0.10, 0.12, 0.11]},
                           ("var", "warm"): {"err": [0.16, 0.16, 0.16]}}), SEEDS)
    res = evaluate_rules(spec, gv, ["warm"], "ref", "var")
    row = res["err"]["rows"][0]
    assert row["limit"] == pytest.approx(0.15) and row["status"] == "UNDETERMINED"   # 0.01 beyond, floor 0.02
    assert res["err"]["status"] == "UNDETERMINED"


def test_missing_values_gain_and_all_of(tmp_path):
    description, spec = spec_with(tmp_path, """\
rules:
  cut: {kind: no_worse, value: m.cut, direction: higher_is_better, tolerance: {absolute: 0.1}, neutral: -0.15,
        missing: not_judged, missing_run_value: 0.0, role: part}
  late: {kind: no_worse, value: m.late, missing: not_judged, role: part}
  lower: {kind: gain, value: m.err, condition: {below_reference_by: 0.01}, share: 1.0}
  closer: {kind: gain, value: m.bias, condition: closer_to_zero, share: 0.5}
  comfort: {kind: all_of, rules: [cut, late]}
evaluation: {undetermined: none}
""")
    gv = GroupValues(runs({
        ("ref", "warm"): {"cut": [None, None, None], "late": [None, None, None], "err": [0.2] * 3, "bias": [-0.2] * 3},
        ("var", "warm"): {"cut": [-0.3, None, None], "late": [None, None, None], "err": [0.1] * 3, "bias": [0.1] * 3},
        ("ref", "cold"): {"cut": [-0.1] * 3, "late": [1.0] * 3, "err": [0.2] * 3, "bias": [-0.2] * 3},
        ("var", "cold"): {"cut": [-0.1] * 3, "late": [1.0] * 3, "err": [0.195] * 3, "bias": [-0.3] * 3},
    }), SEEDS)
    res = evaluate_rules(spec, gv, ["warm", "cold"], "ref", "var")
    cut_warm = res["cut"]["rows"][0]
    assert cut_warm["reference"] == 0.0 and cut_warm["variant"] == pytest.approx(-0.1)   # missing runs read 0
    assert res["late"]["judged"] == 1 and res["late"]["rows"][0]["status"] == "NOT JUDGED"
    assert res["comfort"]["status"] == "PASS"
    assert [r["gain"] for r in res["lower"]["rows"]] == [True, False] and res["lower"]["status"] == "NOT REACHED"
    assert res["closer"]["status"] == "REACHED"                       # one of two groups, share 0.5
    assert verdict(spec, res, True, True) == "NO GAIN (lower not reached)"
    assert verdict(spec, res, False, True).startswith("INVALID")
    assert verdict(spec, res, True, False).startswith("NO VERDICT")
    assert spec.judged_cells(description) == ["warm", "cold"]


@pytest.mark.parametrize("extra, message", [
    ("rules:\n  r: {kind: better, value: m.x}\n", "kind"),
    ("rules:\n  r: {kind: no_worse, value: other.x}\n", "declared metric"),
    ("rules:\n  r: {kind: gain, value: m.x, condition: smaller}\n", "condition"),
    ("rules:\n  r: {kind: all_of, rules: [missing]}\n", "unknown rule"),
    ("metrics:\n  m2: {function: no_such_metric}\n", "unknown metric"),
    ("precondition:\n  - {kind: table, table: none, check: ok}\n", "not a declared table"),
    ("reported_cells: [nowhere]\n", "reported_cells"),
])
def test_evaluation_description_errors(tmp_path, extra, message):
    text = BENCH + extra
    if extra.startswith("metrics:"):
        text = BENCH.replace("metrics:\n  m: {function: b_episode_counters}\n", extra)
    (tmp_path / "bench.yaml").write_text(text)
    with pytest.raises(DescriptionError, match=message):
        parse_evaluation(load_description(tmp_path))


def test_bench_metrics_module_registers_for_its_bench_only(tmp_path):
    (tmp_path / "metrics.py").write_text(
        "from vtbench.metrics import metric, table\n"
        "@metric('local_count', requires=['record.n_calc'])\n"
        "def local_count(run):\n    return {'n': run.channel('record.n_calc')}\n"
        "@table('local_table')\n"
        "def local_table(context):\n    return {'runs': len(context.runs)}\n")
    description, spec = spec_with(tmp_path, "tables:\n  local_table: {}\n")
    assert "local_count" in spec.registry.metrics and "local_table" in spec.registry.tables
    from vtbench.metrics import LIBRARY
    assert "local_count" not in LIBRARY.metrics
    assert description.bench_metrics_file == tmp_path / "metrics.py"
