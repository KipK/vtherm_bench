from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from vtbench.arms.isolation import check_imports
from vtbench.arms.snapshot import SnapshotError, SnapshotRequest, ensure_snapshot, verify_snapshot


def test_clean_snapshot_is_built_once_and_reused(source_repo, tmp_path):
    cache = tmp_path / "cache"
    request = SnapshotRequest(source="demo", repository=source_repo["repo"], ref="main")
    first, built = ensure_snapshot(request, cache)
    assert built
    assert first.commit == source_repo["commit"]
    assert (first.root / "custom_components/demo/algo.py").read_text() == "GAIN = 1.0\n"
    assert (first.root / "custom_components/demo/__pycache__").is_dir()   # compiled once
    second, built_again = ensure_snapshot(request, cache)
    assert not built_again
    assert second == first
    assert verify_snapshot(first) is None


def test_patch_and_untracked_archive_change_the_key(source_repo, tmp_path):
    cache = tmp_path / "cache"
    clean, _ = ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "main"), cache)
    patched, _ = ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "main", source_repo["patch"],
                                                 source_repo["archive"]), cache)
    assert patched.key != clean.key
    assert (patched.root / "custom_components/demo/algo.py").read_text() == "GAIN = 2.0\n"
    assert (patched.root / "custom_components/demo/extra.py").read_text() == "EXTRA = True\n"
    assert patched.file_count == clean.file_count + 1


def test_patch_made_on_another_commit_is_refused(source_repo, tmp_path):
    other = source_repo["patch"].read_text().replace(source_repo["commit"], "0" * 40)
    bad = tmp_path / "other.patch"
    bad.write_text(other)
    with pytest.raises(SnapshotError, match="patch made on"):
        ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "main", bad), tmp_path / "cache")


def test_unknown_ref_is_refused(source_repo, tmp_path):
    with pytest.raises(SnapshotError, match="not a commit"):
        ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "no-such-ref"), tmp_path / "cache")


def test_changed_file_is_detected(source_repo, tmp_path):
    snap, _ = ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "main"), tmp_path / "cache")
    target = snap.root / "custom_components/demo/algo.py"
    os.chmod(target, 0o644)
    target.write_text("GAIN = 3.0\n")
    assert "files changed" in verify_snapshot(snap)


def test_import_check_accepts_own_tree_and_reports_outside_module(source_repo, tmp_path):
    snap, _ = ensure_snapshot(SnapshotRequest("demo", source_repo["repo"], "main"), tmp_path / "cache")
    python = Path(sys.executable)
    ok = check_imports(python, [snap.root], ("custom_components.demo.algo",),
                       {"custom_components.demo": snap.root})
    assert ok["errors"] == []
    assert ok["checked"]["custom_components.demo"] >= 2
    wrong = check_imports(python, [snap.root], ("custom_components.demo.algo",),
                          {"custom_components.demo": tmp_path / "elsewhere"})
    assert any("expected under" in e for e in wrong["errors"])
