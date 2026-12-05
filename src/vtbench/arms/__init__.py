"""Arm and dependency trees of a bench: snapshots and import isolation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..algorithms import get_adapter
from ..config import MachineConfig
from ..description import BenchDescription
from .isolation import check_imports, current_python
from .snapshot import Snapshot, SnapshotError, SnapshotRequest, ensure_snapshot, verify_snapshot

__all__ = [
    "BenchTrees",
    "Snapshot",
    "SnapshotError",
    "check_bench_isolation",
    "prepare_bench_trees",
    "verify_snapshot",
]


@dataclass(frozen=True)
class BenchTrees:
    arms: dict[str, Snapshot]
    dependencies: dict[str, Snapshot]
    dependency_import_roots: dict[str, Path]

    def sys_path_for(self, arm: str) -> list[Path]:
        """Import path of a worker running ``arm``: the arm tree first, then the dependency roots."""
        return [self.arms[arm].root, *self.dependency_import_roots.values()]


def prepare_bench_trees(description: BenchDescription, config: MachineConfig,
                        report=lambda message: None) -> BenchTrees:
    """Build (or find in the cache) the snapshot of every arm and dependency of the bench."""
    arms: dict[str, Snapshot] = {}
    source_repo = config.repository(description.source)
    for arm in description.arms.values():
        request = SnapshotRequest(
            source=description.source, repository=source_repo, ref=arm.ref,
            patch=description.folder / arm.patch if arm.patch else None,
            untracked=description.folder / arm.untracked if arm.untracked else None,
        )
        snapshot, built = ensure_snapshot(request, config.arms_dir)
        report(f"arm {arm.name}: {'built' if built else 'cached'} {snapshot.root.name}")
        arms[arm.name] = snapshot
    dependencies: dict[str, Snapshot] = {}
    roots: dict[str, Path] = {}
    for dep in description.dependencies.values():
        request = SnapshotRequest(source=dep.name, repository=config.repository(dep.name), ref=dep.ref)
        snapshot, built = ensure_snapshot(request, config.arms_dir)
        report(f"dependency {dep.name}: {'built' if built else 'cached'} {snapshot.root.name}")
        dependencies[dep.name] = snapshot
        roots[dep.name] = snapshot.root / dep.import_root
    return BenchTrees(arms=arms, dependencies=dependencies, dependency_import_roots=roots)


def check_bench_isolation(description: BenchDescription, trees: BenchTrees,
                          python: Path | None = None) -> dict[str, dict]:
    """Isolation check of every arm; returns arm name -> check result."""
    adapter = get_adapter(description.algorithm)
    packages = adapter.dependency_packages()
    results = {}
    for arm_name, snapshot in trees.arms.items():
        owners = {adapter.import_check.arm_package: snapshot.root}
        for dep_name, root in trees.dependency_import_roots.items():
            if dep_name in packages:
                owners[packages[dep_name]] = root
        results[arm_name] = check_imports(python or current_python(), trees.sys_path_for(arm_name),
                                          adapter.import_check.modules, owners)
    return results
