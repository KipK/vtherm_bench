"""Lot runner on a real SmartPI snapshot: two workers, quarter-hour runs, metrics, resume, a failed run, evaluation.

Skipped when the arm cache holds no SmartPI snapshot with a plugin factory (``vtbench snapshot`` builds them).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vtbench.arms import BenchTrees
from vtbench.arms.snapshot import Snapshot
from vtbench.config import MachineConfig
from vtbench.description import load_description
from vtbench.evaluation import evaluate, load_lot, parse_evaluation
from vtbench.runner import RunKey, run_set

ARMS = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"

BENCH = """\
name: runner_demo
question: q
algorithm: smartpi
source: vtherm_smartpi
reference_arm: base
arms:
  base: {ref: main}
  same: {ref: main}
duration_h: 0.25
seeds: [1, 2]
clock: {start_local: "06:00"}
algorithm_options: {home_position: [47.0, -30.0]}
cells:
  slow_room:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
metrics:
  learning: {function: learning_timings}
  local: {function: seed_check}
rules:
  speed: {kind: no_worse, value: learning.first_published_censored_h}
"""

BENCH_METRICS = """\
from vtbench.metrics import metric

@metric("seed_check", requires=["record.seed"])
def seed_check(run):
    if run.seed == 2 and run.arm == "same":
        raise RuntimeError("deliberate failure")
    return {"seed": run.seed}
"""


def _snapshot() -> Path | None:
    found = sorted(p for p in ARMS.glob("vtherm_smartpi-*")
                   if (p / "custom_components" / "vtherm_smartpi" / "factory.py").is_file())
    return found[-1] if found else None


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(_snapshot() is None or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
def test_runner_workers_resume_failure_and_evaluation(tmp_path):
    folder = tmp_path / "bench"
    folder.mkdir()
    (folder / "bench.yaml").write_text(BENCH)
    (folder / "metrics.py").write_text(BENCH_METRICS)
    description = load_description(folder)
    root = _snapshot()
    snap = Snapshot(key=f"key-{root.name}", root=root, source="vtherm_smartpi", commit="c", patch_sha256=None,
                    untracked_sha256=None, tree_sha256="t", file_count=0)
    trees = BenchTrees(arms={"base": snap, "same": snap}, dependencies={},
                       dependency_import_roots={"vtherm_api": _api_root()})
    config = MachineConfig(cache_dir=tmp_path / "cache")
    keys = [RunKey(a, c, s, 0.25) for a, c, s in description.run_keys()]
    out = tmp_path / "lot"
    messages: list[str] = []
    result = run_set(description, trees, config, keys, out, freeze_id="f1", evaluation_id="e1", jobs=2,
                     report=messages.append)
    assert sorted(result.done) == ["base/slow_room/seed_1", "base/slow_room/seed_2", "same/slow_room/seed_1"]
    assert [f["run"] for f in result.failed] == ["same/slow_room/seed_2"]
    failed = json.loads((out / "same/slow_room/seed_2/error.json").read_text())
    assert "deliberate failure" in failed["error"]
    record = json.loads((out / "base/slow_room/seed_1/record.json").read_text())
    assert record["freeze_id"] == "f1" and record["imports"]["outside"] == [] and record["imports"]["checked"] > 10
    assert record["arm_snapshot"]["key"] == snap.key
    metrics = json.loads((out / "base/slow_room/seed_1/metrics.json").read_text())
    assert metrics["evaluation_id"] == "e1" and metrics["metrics"]["local"] == {"seed": 1}
    events = [json.loads(line)["event"] for line in (out / "progress.jsonl").read_text().splitlines()]
    assert events[0] == "start" and events[-1] == "end" and events.count("run_done") == 3
    # resume: the runs done are skipped, the failed one is tried again (and fails again)
    again = run_set(description, trees, config, keys, out, freeze_id="f1", evaluation_id="e1", jobs=2,
                    report=messages.append)
    assert len(again.skipped) == 3 and [f["run"] for f in again.failed] == ["same/slow_room/seed_2"]
    # evaluation of the lot: the failed run makes it invalid; the same tree in both arms gives identical values
    spec = parse_evaluation(description)
    lot = load_lot(description, spec, out, evaluation_id="e1", calc_states={})
    assert lot.recomputed == 0 and len(lot.runs) == 3 and lot.failed[0]["run"] == "same/slow_room/seed_2"
    res = evaluate(description, spec, lot, out, {"freeze_id": "f1", "evaluation_id": "e1", "record": {
        "runs": {"arms": {"base": {"key": snap.key}, "same": {"key": snap.key}}}}}, freeze_checked=False)
    assert res["validity"]["status"] == "FAIL" and res["verdicts"]["same"] == "INVALID (validity)"
    row = res["rules"]["same"]["speed"]["rows"][0]
    assert row["reference"] == row["variant"] or row["variant"] is None
