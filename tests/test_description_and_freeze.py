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
