from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from vtbench.arms import prepare_bench_trees
from vtbench.config import MachineConfig
from vtbench.description import DescriptionError, load_description
from vtbench.freeze import check_freeze, write_freeze

BENCH_YAML = """\
name: demo_bench
question: does the patch change the gain?
algorithm: smartpi
source: demo
reference_arm: current
arms:
  current: {ref: main}
  doubled_gain: {ref: main, patch: arms/doubled_gain.patch, untracked: arms/doubled_gain.untracked.tgz}
"""


@pytest.fixture
def bench(source_repo, tmp_path) -> Path:
    folder = tmp_path / "bench"
    (folder / "arms").mkdir(parents=True)
    shutil.copy(source_repo["patch"], folder / "arms/doubled_gain.patch")
    shutil.copy(source_repo["archive"], folder / "arms/doubled_gain.untracked.tgz")
    (folder / "bench.yaml").write_text(BENCH_YAML)
    return folder


def test_description_loads(bench):
    description = load_description(bench)
    assert description.name == "demo_bench"
    assert set(description.arms) == {"current", "doubled_gain"}
    assert description.arms["doubled_gain"].patch == Path("arms/doubled_gain.patch")


@pytest.mark.parametrize("edit, message", [
    (lambda s: s + "colour: blue\n", "unknown keys"),
    (lambda s: s.replace("reference_arm: current", "reference_arm: other"), "reference_arm"),
    (lambda s: s.replace("doubled_gain:", "DoubledGain:"), "lower case"),
    (lambda s: s.replace("arms/doubled_gain.patch", "../outside.patch"), "inside the bench folder"),
    (lambda s: s.replace("arms/doubled_gain.patch", "arms/missing.patch"), "file not found"),
])
def test_description_errors(bench, edit, message):
    path = bench / "bench.yaml"
    path.write_text(edit(path.read_text()))
    with pytest.raises(DescriptionError, match=message):
        load_description(bench)


def test_freeze_round_trip_and_detection(bench, source_repo, tmp_path):
    config = MachineConfig(repositories={"demo": source_repo["repo"]}, cache_dir=tmp_path / "cache")
    description = load_description(bench)
    trees = prepare_bench_trees(description, config)
    _, fid = write_freeze(description, trees)
    result = check_freeze(description, trees)
    assert result.ok and result.current_id == fid

    (bench / "bench.yaml").write_text(BENCH_YAML.replace("does the patch", "does a patch"))
    changed = check_freeze(load_description(bench), trees)
    assert not changed.ok
    assert any(d.startswith("description_sha256") for d in changed.differences)


def test_freeze_id_follows_the_run_inputs_only(bench, source_repo, tmp_path):
    config = MachineConfig(repositories={"demo": source_repo["repo"]}, cache_dir=tmp_path / "cache")
    description = load_description(bench)
    trees = prepare_bench_trees(description, config)
    path, fid = write_freeze(description, trees)
    import json
    eid = json.loads(path.read_text())["evaluation_id"]

    # the question and the evaluation sections change neither the run inputs nor (for the question) the evaluation
    (bench / "bench.yaml").write_text(BENCH_YAML.replace("does the patch", "does a patch")
                                      + "evaluation: {undetermined: none}\n")
    check = check_freeze(load_description(bench), trees)
    assert not check.ok and check.current_id == fid and check.current_evaluation_id != eid
    _, fid2 = write_freeze(load_description(bench), trees)
    stored = json.loads(path.read_text())
    assert fid2 == fid and stored["evaluation_changes"][-1]["from"] == eid

    # a bench metrics.py belongs to the evaluation part
    (bench / "metrics.py").write_text("X = 1\n")
    check = check_freeze(load_description(bench), trees)
    assert check.current_id == fid and any("metrics.py" in d for d in check.differences)

    # an arm change is a run input
    (bench / "bench.yaml").write_text(BENCH_YAML.replace("current: {ref: main}", "current: {ref: main, note: x}"))
    assert check_freeze(load_description(bench), trees).current_id != fid


def test_freeze_scope_of_the_tool_source():
    from vtbench.freeze import _is_evaluation_code, _is_simulation_code

    # orchestration, report and command line never change a run: outside the freeze id
    for rel in ("runner/__init__.py", "runner/worker.py", "report/__init__.py", "cli.py", "reference.py"):
        assert not _is_simulation_code(rel) and not _is_evaluation_code(rel), rel
    for rel in ("simulation/run.py", "algorithms/smartpi.py", "description/cells.py", "catalog/__init__.py"):
        assert _is_simulation_code(rel), rel
    assert _is_evaluation_code("metrics/library.py") and not _is_simulation_code("evaluation/rules.py")
