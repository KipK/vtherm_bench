"""Schema of the bench description file (``bench.yaml``).

Every mapping is strict: an unknown key is an error, so that a typo never silently falls back to a default.
Paths inside the file are relative to the bench folder (the folder holding ``bench.yaml``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DESCRIPTION_FILE_NAME = "bench.yaml"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


class DescriptionError(Exception):
    pass


@dataclass(frozen=True)
class ArmSpec:
    """One arm: a source tree at a git ref, optionally changed by a patch and extra files."""

    name: str
    ref: str
    patch: Path | None = None
    untracked: Path | None = None
    note: str = ""


@dataclass(frozen=True)
class DependencySpec:
    """A repository the arms import (for example the plugin contract package), pinned at a git ref."""

    name: str
    ref: str
    import_root: str = "."


@dataclass(frozen=True)
class BenchDescription:
    path: Path
    name: str
    question: str
    algorithm: str
    source: str
    arms: dict[str, ArmSpec]
    reference_arm: str
    dependencies: dict[str, DependencySpec] = field(default_factory=dict)

    @property
    def folder(self) -> Path:
        return self.path.parent

    def referenced_files(self) -> list[Path]:
        """Files of the bench folder that the description points to (they are part of the freeze)."""
        files = []
        for arm in self.arms.values():
            files.extend(p for p in (arm.patch, arm.untracked) if p is not None)
        return files


def _check_keys(where: str, data: Any, required: set[str], optional: set[str]) -> dict:
    if not isinstance(data, dict):
        raise DescriptionError(f"{where}: expected a mapping, got {type(data).__name__}")
    missing = required - set(data)
    if missing:
        raise DescriptionError(f"{where}: missing keys {sorted(missing)}")
    unknown = set(data) - required - optional
    if unknown:
        raise DescriptionError(f"{where}: unknown keys {sorted(unknown)}")
    return data


def _check_name(where: str, name: Any) -> str:
    if not isinstance(name, str) or not NAME_PATTERN.match(name):
        raise DescriptionError(f"{where}: name '{name}' must be lower case letters, digits and underscores")
    return name


def _ref(where: str, value: Any) -> str:
    if not isinstance(value, (str, int)) or not str(value).strip():
        raise DescriptionError(f"{where}: ref must be a non-empty git ref")
    return str(value).strip()


def _bench_file(folder: Path, where: str, value: Any) -> Path:
    if not isinstance(value, str) or not value:
        raise DescriptionError(f"{where}: expected a path relative to the bench folder")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise DescriptionError(f"{where}: '{value}' must stay inside the bench folder")
    if not (folder / path).is_file():
        raise DescriptionError(f"{where}: file not found: {folder / path}")
    return path


def find_description(target: Path) -> Path:
    """Accept a bench folder or the description file itself."""
    target = target.expanduser().resolve()
    path = target / DESCRIPTION_FILE_NAME if target.is_dir() else target
    if not path.is_file():
        raise DescriptionError(f"no bench description at {path}")
    return path


def load_description(target: Path) -> BenchDescription:
    path = find_description(target)
    folder = path.parent
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as err:
        raise DescriptionError(f"{path}: invalid YAML: {err}") from err
    top = _check_keys(
        str(path), data,
        required={"name", "question", "algorithm", "source", "arms", "reference_arm"},
        optional={"dependencies"},
    )
    arms: dict[str, ArmSpec] = {}
    arms_data = top["arms"]
    if not isinstance(arms_data, dict) or not arms_data:
        raise DescriptionError("arms: expected a non-empty mapping")
    for arm_name, arm_data in arms_data.items():
        where = f"arms.{arm_name}"
        _check_name(where, arm_name)
        spec = _check_keys(where, arm_data, required={"ref"}, optional={"patch", "untracked", "note"})
        arms[arm_name] = ArmSpec(
            name=arm_name,
            ref=_ref(where, spec["ref"]),
            patch=_bench_file(folder, f"{where}.patch", spec["patch"]) if "patch" in spec else None,
            untracked=_bench_file(folder, f"{where}.untracked", spec["untracked"]) if "untracked" in spec else None,
            note=str(spec.get("note", "")),
        )
    reference_arm = top["reference_arm"]
    if reference_arm not in arms:
        raise DescriptionError(f"reference_arm '{reference_arm}' is not an arm")
    dependencies: dict[str, DependencySpec] = {}
    for dep_name, dep_data in (top.get("dependencies") or {}).items():
        where = f"dependencies.{dep_name}"
        _check_name(where, dep_name)
        spec = _check_keys(where, dep_data, required={"ref"}, optional={"import_root"})
        dependencies[dep_name] = DependencySpec(
            name=dep_name, ref=_ref(where, spec["ref"]), import_root=str(spec.get("import_root", ".")))
    return BenchDescription(
        path=path,
        name=_check_name("name", top["name"]),
        question=str(top["question"]).strip(),
        algorithm=_check_name("algorithm", top["algorithm"]),
        source=_check_name("source", top["source"]),
        arms=arms,
        reference_arm=reference_arm,
        dependencies=dependencies,
    )
