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
from vtbench import runner as runner_module
from vtbench.evaluation import evaluate, load_lot, parse_evaluation
from vtbench.report import ReportBuilder, data_file_name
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
    live = ReportBuilder(description, out, folder / "report", source="lot", keys=description.run_keys(),
                         seeds=list(description.seeds), cells=list(description.cells), duration_h=0.25,
                         freeze={"freeze_id": "f1", "evaluation_id": "e1"})
    live.install()
    live.write_manifest()
    result = run_set(description, trees, config, keys, out, freeze_id="f1", evaluation_id="e1", jobs=2,
                     report=messages.append, on_event=live.on_event)
    assert sorted(result.done) == ["base/slow_room/seed_1", "base/slow_room/seed_2", "same/slow_room/seed_1"]
    assert [f["run"] for f in result.failed] == ["same/slow_room/seed_2"]
    failed = json.loads((out / "same/slow_room/seed_2/error.json").read_text())
    assert "deliberate failure" in failed["error"]
    record = json.loads((out / "base/slow_room/seed_1/record.json").read_text())
    assert record["freeze_id"] == "f1" and record["imports"]["outside"] == [] and record["imports"]["checked"] > 10
    assert record["arm_snapshot"]["key"] == snap.key
    metrics = json.loads((out / "base/slow_room/seed_1/metrics.json").read_text())
    assert metrics["evaluation_id"] == "e1" and metrics["metrics"]["local"] == {"seed": 1}
    entries = [json.loads(line) for line in (out / "progress.jsonl").read_text().splitlines()]
    events = [e["event"] for e in entries]
    assert events[0] == "start" and events[-1] == "end" and events.count("run_done") == 3
    assert all(e["peak_rss_mb"] > 50 for e in entries if e["event"] == "run_done")
    assert all(v > 50 for v in result.memory["peak_rss_mb"].values()) and result.stopped is None
    # the live report followed the lot: a data file per finished run, the final state in the manifest
    manifest = live.manifest()
    assert manifest["progress"]["state"] == "finished" and manifest["progress"]["counts"]["done"] == 3
    assert manifest["progress"]["counts"]["failed"] == 1
    for rid in result.done:
        arm, cell, seed = rid.split("/")
        assert (folder / "report" / "data" / data_file_name(arm, cell, int(seed.split("_")[1]))).is_file()
    assert "same" in manifest["provisional_rules"] and "speed" in manifest["provisional_rules"]["same"]
    assert (folder / "report" / "index.html").is_file() and (folder / "report" / "data" / "manifest.js").is_file()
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


@pytest.mark.skipif(_snapshot() is None or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
def test_runner_stops_on_low_memory(tmp_path, monkeypatch):
    """A memory floor above the machine's memory stops the lot at the first sample: no run is recorded."""
    folder = tmp_path / "bench"
    folder.mkdir()
    (folder / "bench.yaml").write_text(BENCH.replace("duration_h: 0.25", "duration_h: 24"))
    (folder / "metrics.py").write_text(BENCH_METRICS)
    description = load_description(folder)
    root = _snapshot()
    snap = Snapshot(key=f"key-{root.name}", root=root, source="vtherm_smartpi", commit="c", patch_sha256=None,
                    untracked_sha256=None, tree_sha256="t", file_count=0)
    trees = BenchTrees(arms={"base": snap, "same": snap}, dependencies={},
                       dependency_import_roots={"vtherm_api": _api_root()})
    monkeypatch.setattr(runner_module, "MEMORY_WATCH_S", 0.2)
    keys = [RunKey(a, c, s, 24) for a, c, s in description.run_keys()]
    out = tmp_path / "lot"
    result = run_set(description, trees, MachineConfig(cache_dir=tmp_path / "cache"), keys, out, freeze_id="f1",
                     evaluation_id=None, jobs=2, report=lambda _m: None, min_free_mb=1e9)
    assert result.stopped and "under the floor" in result.stopped
    assert not result.done and not result.failed
    assert not list(out.rglob("record.json"))
    events = [json.loads(line)["event"] for line in (out / "progress.jsonl").read_text().splitlines()]
    assert "memory_low" in events and events[-1] == "end"


@pytest.mark.skipif(_snapshot() is None or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
def test_runner_records_a_dead_worker_and_goes_on(tmp_path):
    """A worker process that dies during a run (here: killed by its own metric) fails that run with the exit code; a
    new worker takes the remaining runs and the lot ends."""
    folder = tmp_path / "bench"
    folder.mkdir()
    (folder / "bench.yaml").write_text(BENCH)
    (folder / "metrics.py").write_text(BENCH_METRICS.replace('raise RuntimeError("deliberate failure")',
                                                             "import os; os._exit(9)"))
    description = load_description(folder)
    root = _snapshot()
    snap = Snapshot(key=f"key-{root.name}", root=root, source="vtherm_smartpi", commit="c", patch_sha256=None,
                    untracked_sha256=None, tree_sha256="t", file_count=0)
    trees = BenchTrees(arms={"base": snap, "same": snap}, dependencies={},
                       dependency_import_roots={"vtherm_api": _api_root()})
    # the dying run first in its arm, so that its arm still has a run left for a new worker
    keys = [RunKey("same", "slow_room", 2, 0.25), RunKey("same", "slow_room", 1, 0.25),
            RunKey("base", "slow_room", 1, 0.25)]
    out = tmp_path / "lot"
    result = run_set(description, trees, MachineConfig(cache_dir=tmp_path / "cache"), keys, out, freeze_id="f1",
                     evaluation_id=None, jobs=1, report=lambda _m: None)
    assert [f["run"] for f in result.failed] == ["same/slow_room/seed_2"]
    assert "worker exited with code 9" in result.failed[0]["error"]
    assert "exited with code 9" in json.loads((out / "same/slow_room/seed_2/error.json").read_text())["error"]
    assert sorted(result.done) == ["base/slow_room/seed_1", "same/slow_room/seed_1"]
    entries = [json.loads(line) for line in (out / "progress.jsonl").read_text().splitlines()]
    exits = [e for e in entries if e["event"] == "worker_exit"]
    assert exits[0]["code"] == 9 and entries[-1]["event"] == "end"
