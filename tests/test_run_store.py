"""Run store: run keys from the run's own inputs, lot links, reuse across freezes, migration of the old layout, the
``validate`` check of the identity channels.

The lot test runs real quarter-hour SmartPI runs; it is skipped when the arm cache holds no SmartPI snapshot."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from vtbench.arms import BenchTrees
from vtbench.arms.snapshot import Snapshot
from vtbench.cli import main
from vtbench.config import MachineConfig
from vtbench.description import load_description
from vtbench.runner import RunKey, run_set
from vtbench.runner.store import KEY_FILE, RunStore, StoreError, migrate_lot, run_key

from test_runner import BENCH, BENCH_METRICS, _api_root, _snapshot


def _snap(key: str, root: Path = Path("/nowhere")) -> Snapshot:
    return Snapshot(key=key, root=root, source="vtherm_smartpi", commit="c", patch_sha256=None,
                    untracked_sha256=None, tree_sha256="t", file_count=0)


def _bench(tmp_path: Path, text: str, name: str = "bench") -> Path:
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    (folder / "bench.yaml").write_text(text)
    (folder / "metrics.py").write_text(BENCH_METRICS)
    return folder


def _keys(folder: Path, trees: BenchTrees) -> dict[str, str]:
    description = load_description(folder)
    store = RunStore.for_lot(folder.parent / "runs", description, trees, description.run_keys(),
                             description.duration_h)
    return {rid: run.key for rid, run in store.runs.items()}


def test_run_key_follows_the_run_inputs_only(tmp_path):
    trees = BenchTrees(arms={"base": _snap("k1"), "same": _snap("k1")}, dependencies={},
                       dependency_import_roots={})
    first = _keys(_bench(tmp_path, BENCH, "a"), trees)
    assert len(set(first.values())) == 4          # arm, cell and seed are inputs
    # more seeds, another cell, another arm, notes, question, evaluation: the existing keys stay
    new_cell = ("  outdoor_5c:\n    plant: two_node_slow_heavy_walls\n    emitter: delay_70s_lag_520s\n"
                "    sensor: precise_0p01_noise_0p02_heartbeat_10min\n    actuator: switch_cycle_10min\n"
                "    outdoor: {constant_c: 5.0}\n    setpoint: {daily: [{at: \"06:00\", c: 20.0}]}\n")
    grown = BENCH.replace("seeds: [1, 2]", "seeds: [1, 2, 3]").replace("question: q", "question: other") \
        .replace("  same: {ref: main}", "  same: {ref: main, note: n}\n  third: {ref: main}") \
        .replace("metrics:\n", new_cell + "metrics:\n") \
        .replace("rules:", "rules:\n  other: {kind: no_worse, value: learning.first_published_h}")
    trees3 = BenchTrees(arms={"base": _snap("k1"), "same": _snap("k1"), "third": _snap("k1")}, dependencies={},
                        dependency_import_roots={})
    after = _keys(_bench(tmp_path, grown, "b"), trees3)
    assert len(after) == 2 * 3 * 3
    assert all(after[rid] == key for rid, key in first.items())
    # a changed arm tree, duration, option, plant or dependency changes the key
    other_arm = BenchTrees(arms={"base": _snap("k2"), "same": _snap("k1")}, dependencies={},
                           dependency_import_roots={})
    changed = _keys(_bench(tmp_path, BENCH, "c"), other_arm)
    assert changed["base/slow_room/seed_1"] != first["base/slow_room/seed_1"]
    assert changed["same/slow_room/seed_1"] == first["same/slow_room/seed_1"]
    for edit in (lambda s: s.replace("duration_h: 0.25", "duration_h: 0.5"),
                 lambda s: s.replace("home_position: [47.0, -30.0]", "home_position: [46.0, -30.0]"),
                 lambda s: s.replace("constant_c: 10.0", "constant_c: 9.0"),
                 lambda s: s.replace('start_local: "06:00"', 'start_local: "07:00"')):
        assert _keys(_bench(tmp_path, edit(BENCH), "d"), trees)["base/slow_room/seed_1"] \
            != first["base/slow_room/seed_1"]
    with_dep = BenchTrees(arms=trees.arms, dependencies={"vtherm_api": _snap("api")}, dependency_import_roots={})
    assert _keys(_bench(tmp_path, BENCH, "e"), with_dep)["base/slow_room/seed_1"] != first["base/slow_room/seed_1"]


def _old_run(folder: Path, store: RunStore, rid: str, freeze_id: str, spec: dict | None = None) -> None:
    folder.mkdir(parents=True)
    np.savez_compressed(folder / "trace.npz", grid_air=np.array([20.0, 20.5]))
    run = store.runs[rid]
    record = {"run": rid, "spec": spec if spec is not None else run.inputs["spec"], "freeze_id": freeze_id,
              "arm_snapshot": {"key": run.inputs["arm_snapshot"]}}
    (folder / "record.json").write_text(json.dumps(record))
    (folder / "metrics.json").write_text(json.dumps({"evaluation_id": "e", "metrics": {"x": {"v": 1}}}))


def test_migration_moves_unchanged_and_links(tmp_path):
    folder = _bench(tmp_path, BENCH)
    description = load_description(folder)
    trees = BenchTrees(arms={"base": _snap("k1"), "same": _snap("k1")}, dependencies={}, dependency_import_roots={})
    runs = tmp_path / "runs" / "bench"
    store = RunStore.for_lot(runs, description, trees, description.run_keys(), 0.25)
    lot = runs / "f1"
    rids = list(store.runs)
    for rid in rids[:3]:
        _old_run(lot / rid, store, rid, "f1")
    before = {rid: {p.name: p.read_bytes() for p in (lot / rid).iterdir()} for rid in rids[:3]}
    # a record of another freeze, or another specification: nothing moves
    _old_run(lot / rids[3], store, rids[3], "f0")
    with pytest.raises(StoreError, match="recorded under freeze f0"):
        migrate_lot(store, lot, "f1")
    assert not (lot / rids[0]).is_symlink() and not store.root.exists()
    (lot / rids[3] / "record.json").write_text(json.dumps({"freeze_id": "f1", "spec": {"arm": "x"},
                                                           "arm_snapshot": {"key": "k1"}}))
    with pytest.raises(StoreError, match="specification differs"):
        migrate_lot(store, lot, "f1")
    for p in (lot / rids[3]).iterdir():
        p.unlink()
    (lot / rids[3]).rmdir()
    result = migrate_lot(store, lot, "f1")
    assert [m["run"] for m in result.moved] == rids[:3] and result.absent == [rids[3]]
    for rid in rids[:3]:
        assert (lot / rid).is_symlink() and (lot / rid).resolve() == store.folder(rid).resolve()
        files = {p.name: p.read_bytes() for p in (lot / rid).iterdir() if p.name != KEY_FILE}
        assert files == before[rid]
        assert json.loads((store.folder(rid) / KEY_FILE).read_text())["key"] == run_key(store.runs[rid].inputs)
        assert store.is_done(rid)
    assert json.loads((lot / "runs.json").read_text())["runs"] == {r: s.key for r, s in store.runs.items()}
    # a second migration finds the links; a lot of a new freeze links the same stored runs
    assert migrate_lot(store, lot, "f1").already == rids[:3]
    assert store.prepare_lot(runs / "f2", "f2") == rids[:3]
    assert (runs / "f2" / rids[0]).resolve() == store.folder(rids[0]).resolve()
    # a run folder of the old layout in a lot: linking refuses
    (runs / "f3" / rids[0]).mkdir(parents=True)
    with pytest.raises(StoreError, match="migrate"):
        store.link(runs / "f3", rids[0])


def test_validate_checks_the_identity_channels(tmp_path, capsys):
    text = BENCH.replace("rules:", "validity:\n  identical_until:\n    event: {channel: calc.t, above: 10}\n"
                                   "    ignore_channels: [on_percent]\nrules:")
    assert main(["validate", str(_bench(tmp_path, text, "a"))]) == 2
    err = capsys.readouterr().err
    assert "'calc.t' is not a calculation channel of the smartpi adapter; write the bare name 't'" in err
    assert main(["validate", str(_bench(tmp_path, text.replace("calc.t", "t"), "b"))]) == 0
    capsys.readouterr()
    bad_ignore = text.replace("calc.t", "t").replace("[on_percent]", "[on_percent, kp_typo]")
    assert main(["validate", str(_bench(tmp_path, bad_ignore, "c"))]) == 2
    assert "ignore_channels: 'kp_typo' is not a calculation channel" in capsys.readouterr().err


@pytest.mark.skipif(_snapshot() is None or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
def test_a_lot_with_more_seeds_runs_only_the_new_runs(tmp_path):
    folder = _bench(tmp_path, BENCH.replace("seeds: [1, 2]", "seeds: [1]"))
    root = _snapshot()
    trees = BenchTrees(arms={"base": _snap(f"key-{root.name}", root), "same": _snap(f"key-{root.name}", root)},
                       dependencies={}, dependency_import_roots={"vtherm_api": _api_root()})
    config = MachineConfig(cache_dir=tmp_path / "cache")
    bench_runs = config.runs_dir / "runner_demo"

    def lot(freeze_id: str):
        description = load_description(folder)
        store = RunStore.for_lot(bench_runs, description, trees, description.run_keys(), 0.25)
        store.prepare_lot(bench_runs / freeze_id, freeze_id)
        keys = [RunKey(a, c, s, 0.25) for a, c, s in description.run_keys()]
        return store, run_set(description, trees, config, keys, bench_runs / freeze_id, freeze_id=freeze_id,
                              evaluation_id="e1", jobs=2, report=lambda _m: None, store=store)

    store, first = lot("f1")
    assert sorted(first.done) == ["base/slow_room/seed_1", "same/slow_room/seed_1"] and not first.failed
    made = store.folder("base/slow_room/seed_1")
    assert (bench_runs / "f1" / "base/slow_room/seed_1").resolve() == made.resolve()
    assert json.loads((made / "record.json").read_text())["freeze_id"] == "f1"
    (folder / "bench.yaml").write_text(BENCH)                       # seeds [1, 2]: another freeze
    store2, second = lot("f2")
    assert sorted(second.skipped) == ["base/slow_room/seed_1", "same/slow_room/seed_1"]
    assert sorted(second.done) == ["base/slow_room/seed_2"] and [f["run"] for f in second.failed] == \
        ["same/slow_room/seed_2"]                                   # the bench metric fails on purpose there
    assert store2.folder("base/slow_room/seed_1") == made
    assert (bench_runs / "f2" / "base/slow_room/seed_1").resolve() == made.resolve()
    # resume: the failed run is tried again in the same store folder
    store3, third = lot("f2")
    assert len(third.skipped) == 3 and [f["run"] for f in third.failed] == ["same/slow_room/seed_2"]
    assert (store3.folder("same/slow_room/seed_2") / "error.json").is_file()
