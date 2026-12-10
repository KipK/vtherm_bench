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

from ..simulation.spec import BOILER_KINDS, PLANT_CHANGE_FACTORS, WATER_EMITTERS

DESCRIPTION_FILE_NAME = "bench.yaml"
BENCH_METRICS_FILE_NAME = "metrics.py"
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
# How the arms are driven: the product's own handler through the plugin contract (the only mode of the adapters).
DEFAULT_HANDLER = "product"
# Top-level keys read by the evaluation (``vtbench.evaluation.spec``): they never change a run, so they are hashed
# apart from the run inputs in the freeze (a rule changed after a lot needs a refreeze, not new runs).
EVALUATION_KEYS = ("reported_cells", "validity", "metrics", "tables", "rules", "precondition", "evaluation")
# Keys that change neither a run nor its evaluation.
DOCUMENTATION_KEYS = ("question", "pilot")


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
    # Algorithm options of this arm (same keys as ``algorithm_options``): two arms of the same tree with different
    # options are two arms.
    options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DependencySpec:
    """A repository the arms import (for example the plugin contract package), pinned at a git ref."""

    name: str
    ref: str
    import_root: str = "."


@dataclass(frozen=True)
class CellSpec:
    """One cell: catalog names of the components, programs and start state (resolved by ``cells.run_spec``)."""

    name: str
    plant: str
    emitter: str
    sensor: str
    actuator: str
    outdoor: dict
    setpoint: dict
    mode: str = "HEAT"
    start: dict = field(default_factory=dict)
    legacy: dict = field(default_factory=dict)
    note: str = ""
    # Algorithm options of this cell (same keys as ``algorithm_options``), for example a configured starting value.
    options: dict = field(default_factory=dict)
    # Timed service calls: (hour from the start, service name of the algorithm adapter, service data, arms): ``arms``
    # is the tuple of the arms that make the call, None for every arm.
    events: tuple = ()
    # Timed plant changes: (hour from the start, {factor name: factor}), factors relative to the catalog plant.
    plant_changes: tuple = ()
    # Hot-water section (validated, defaults filled: ``_water``); empty: a cell without hot water.
    water: dict = field(default_factory=dict)


@dataclass(frozen=True)
class PilotSpec:
    """Runs made before the freeze to check a bench (``vtbench pilot``); outside the frozen lot."""

    arms: tuple[str, ...]
    cells: tuple[str, ...]
    seeds: tuple[int, ...]
    duration_h: float | None = None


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
    cells: dict[str, CellSpec] = field(default_factory=dict)
    seeds: tuple[int, ...] = ()
    duration_h: float | None = None
    start_local: str = "06:00"
    algorithm_options: dict = field(default_factory=dict)
    handler: str = DEFAULT_HANDLER
    pilot: "PilotSpec | None" = None
    data: dict = field(default_factory=dict)      # the parsed file (anchors resolved), for hashing and evaluation

    @property
    def evaluation_data(self) -> dict:
        """The evaluation sections of the file (validated by ``vtbench.evaluation.spec``)."""
        return {k: self.data[k] for k in EVALUATION_KEYS if k in self.data}

    def run_inputs_data(self) -> dict:
        """The file without its evaluation and documentation sections: what can change a run."""
        return {k: v for k, v in self.data.items() if k not in EVALUATION_KEYS + DOCUMENTATION_KEYS}

    @property
    def bench_metrics_file(self) -> Path | None:
        """``metrics.py`` of the bench folder: metrics and tables of this bench, registered by name."""
        path = self.folder / BENCH_METRICS_FILE_NAME
        return path if path.is_file() else None

    def run_keys(self) -> list[tuple[str, str, int]]:
        """(arm, cell, seed) of the lot, in the canonical order: arms, then seeds, then cells (description order)."""
        return [(arm, cell, seed) for arm in self.arms for seed in self.seeds for cell in self.cells]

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
        optional={"dependencies", "cells", "seeds", "duration_h", "clock", "algorithm_options", "handler",
                  *EVALUATION_KEYS, "pilot"},
    )
    arms: dict[str, ArmSpec] = {}
    arms_data = top["arms"]
    if not isinstance(arms_data, dict) or not arms_data:
        raise DescriptionError("arms: expected a non-empty mapping")
    for arm_name, arm_data in arms_data.items():
        where = f"arms.{arm_name}"
        _check_name(where, arm_name)
        spec = _check_keys(where, arm_data, required={"ref"}, optional={"patch", "untracked", "note", "options"})
        arms[arm_name] = ArmSpec(
            name=arm_name,
            ref=_ref(where, spec["ref"]),
            patch=_bench_file(folder, f"{where}.patch", spec["patch"]) if "patch" in spec else None,
            untracked=_bench_file(folder, f"{where}.untracked", spec["untracked"]) if "untracked" in spec else None,
            note=str(spec.get("note", "")),
            options=_options(f"{where}.options", spec.get("options")),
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
    cells: dict[str, CellSpec] = {}
    for cell_name, cell_data in (top.get("cells") or {}).items():
        cells[cell_name] = _cell(cell_name, cell_data, set(arms))
    seeds = top.get("seeds") or []
    if not isinstance(seeds, list) or not all(isinstance(s, int) and not isinstance(s, bool) for s in seeds):
        raise DescriptionError("seeds: expected a list of integers")
    duration_h = top.get("duration_h")
    if duration_h is not None and (not isinstance(duration_h, (int, float)) or duration_h <= 0):
        raise DescriptionError("duration_h: expected a positive number")
    clock = _check_keys("clock", top.get("clock") or {}, set(), {"start_local"})
    options = top.get("algorithm_options") or {}
    if not isinstance(options, dict):
        raise DescriptionError("algorithm_options: expected a mapping")
    options = _options("algorithm_options", options)
    for arm in arms.values():
        for cell in cells.values():
            merge_options(options, arm.options, cell.options, where=f"arm {arm.name}, cell {cell.name}")
    pilot = _pilot(top.get("pilot"), arms, cells) if top.get("pilot") is not None else None
    return BenchDescription(
        path=path,
        name=_check_name("name", top["name"]),
        question=str(top["question"]).strip(),
        algorithm=_check_name("algorithm", top["algorithm"]),
        source=_check_name("source", top["source"]),
        arms=arms,
        reference_arm=reference_arm,
        dependencies=dependencies,
        cells=cells,
        seeds=tuple(int(x) for x in seeds),
        duration_h=float(duration_h) if duration_h is not None else None,
        start_local=str(clock.get("start_local", "06:00")),
        algorithm_options=dict(options),
        handler=_check_name("handler", top.get("handler", DEFAULT_HANDLER)),
        pilot=pilot,
        data=top,
    )


def _pilot(data: Any, arms: dict, cells: dict) -> PilotSpec:
    spec = _check_keys("pilot", data, {"cells", "seeds"}, {"arms", "duration_h"})
    pilot_arms = tuple(spec.get("arms") or arms)
    for arm in pilot_arms:
        if arm not in arms:
            raise DescriptionError(f"pilot.arms: unknown arm '{arm}'")
    for cell in spec["cells"]:
        if cell not in cells:
            raise DescriptionError(f"pilot.cells: unknown cell '{cell}'")
    seeds = spec["seeds"]
    if not isinstance(seeds, list) or not seeds or not all(isinstance(s, int) and not isinstance(s, bool) for s in seeds):
        raise DescriptionError("pilot.seeds: expected a non-empty list of integers")
    hours = spec.get("duration_h")
    if hours is not None and (not isinstance(hours, (int, float)) or hours <= 0):
        raise DescriptionError("pilot.duration_h: expected a positive number")
    return PilotSpec(arms=pilot_arms, cells=tuple(spec["cells"]), seeds=tuple(int(s) for s in seeds),
                     duration_h=float(hours) if hours is not None else None)


CELL_REQUIRED = {"plant", "emitter", "sensor", "actuator", "outdoor", "setpoint"}
CELL_OPTIONAL = {"mode", "start", "legacy", "note", "options", "events", "water"}
# Option keys whose values are mappings merged key by key (bench < arm, bench < cell).
MERGED_OPTION_KEYS = ("config",)


def _options(where: str, data: Any) -> dict:
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise DescriptionError(f"{where}: expected a mapping of algorithm options")
    for key in MERGED_OPTION_KEYS:
        if key in data and not isinstance(data[key], dict):
            raise DescriptionError(f"{where}.{key}: expected a mapping")
    return dict(data)


def merge_options(bench: dict, arm: dict, cell: dict, *, where: str = "") -> dict:
    """Algorithm options of one run: the bench's, then the arm's and the cell's on top.

    ``config`` mappings are merged key by key. An option (or a ``config`` key) given by both the arm and the cell is
    an error: neither may silently win.
    """
    out = {k: (dict(v) if k in MERGED_OPTION_KEYS and isinstance(v, dict) else v) for k, v in bench.items()}
    for key in set(arm) & set(cell):
        if key not in MERGED_OPTION_KEYS:
            raise DescriptionError(f"{where}: option '{key}' is set by both the arm and the cell")
        both = sorted(set(arm[key]) & set(cell[key]))
        if both:
            raise DescriptionError(f"{where}: {key} keys {both} are set by both the arm and the cell")
    for source in (arm, cell):
        for key, value in source.items():
            if key in MERGED_OPTION_KEYS:
                out[key] = {**(out.get(key) or {}), **value}
            else:
                out[key] = value
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _events(where: str, data: Any, arm_names: set[str]) -> tuple[tuple, tuple]:
    """Timed events of a cell: service calls ``{at_h, service, data?, arms?, note?}`` (``arms``: only these arms make
    the call; default every arm) and plant changes ``{at_h, plant: {factor: value}, note?}``. Returns (service calls,
    plant changes), each sorted by time."""
    if data is None:
        return (), ()
    if not isinstance(data, list):
        raise DescriptionError(f"{where}: expected a list of timed events")
    services, plant_changes = [], []
    for i, item in enumerate(data):
        at = f"{where}[{i}]"
        if isinstance(item, dict) and "plant" in item:
            spec = _check_keys(at, item, {"at_h", "plant"}, {"note"})
        else:
            spec = _check_keys(at, item, {"at_h", "service"}, {"data", "arms", "note"})
        at_h = spec["at_h"]
        if not _is_number(at_h) or at_h < 0:
            raise DescriptionError(f"{at}.at_h: expected a number of hours >= 0")
        if "plant" in spec:
            factors = _check_keys(f"{at}.plant", spec["plant"], set(), set(PLANT_CHANGE_FACTORS))
            if not factors:
                raise DescriptionError(f"{at}.plant: at least one factor ({', '.join(PLANT_CHANGE_FACTORS)})")
            for key, value in factors.items():
                if not _is_number(value) or value <= 0:
                    raise DescriptionError(f"{at}.plant.{key}: expected a positive number")
            plant_changes.append((float(at_h), {k: float(v) for k, v in factors.items()}))
            continue
        _check_name(f"{at}.service", spec["service"])
        payload = spec.get("data") or {}
        if not isinstance(payload, dict):
            raise DescriptionError(f"{at}.data: expected a mapping")
        only = spec.get("arms")
        if only is not None:
            if not isinstance(only, list) or not only or not all(isinstance(a, str) for a in only):
                raise DescriptionError(f"{at}.arms: expected a non-empty list of arm names")
            unknown = sorted(set(only) - arm_names)
            if unknown:
                raise DescriptionError(f"{at}.arms: unknown arms {unknown}")
        services.append((float(at_h), str(spec["service"]), dict(payload), None if only is None else tuple(only)))
    return tuple(sorted(services, key=lambda e: e[0])), tuple(sorted(plant_changes, key=lambda e: e[0]))


def _outdoor(where: str, data: Any) -> dict:
    """``{constant_c: C}`` or ``{steps: [{from_h, c}, ...]}`` (the first step from 0 h, then later ones in order)."""
    outdoor = _check_keys(where, data, set(), {"constant_c", "steps"})
    if len(outdoor) != 1:
        raise DescriptionError(f"{where}: one program expected (constant_c or steps)")
    if "constant_c" in outdoor:
        if not _is_number(outdoor["constant_c"]):
            raise DescriptionError(f"{where}.constant_c: expected a number")
        return dict(outdoor)
    steps = outdoor["steps"]
    if not isinstance(steps, list) or not steps:
        raise DescriptionError(f"{where}.steps: expected a non-empty list")
    out = []
    for i, item in enumerate(steps):
        step = _check_keys(f"{where}.steps[{i}]", item, {"from_h", "c"}, set())
        if not _is_number(step["from_h"]) or not _is_number(step["c"]):
            raise DescriptionError(f"{where}.steps[{i}]: from_h and c are numbers")
        out.append({"from_h": float(step["from_h"]), "c": float(step["c"])})
    starts = [x["from_h"] for x in out]
    if starts[0] != 0.0 or any(b <= a for a, b in zip(starts, starts[1:])):
        raise DescriptionError(f"{where}.steps: the first step starts at 0 h, the next ones later, in order")
    return {"steps": out}


LEARNING_STARTS = ("bootstrap", "direct")


def _number(where: str, value: Any, *, above: float | None = None, at_least: float | None = None) -> float:
    if not _is_number(value):
        raise DescriptionError(f"{where}: expected a number")
    if above is not None and not value > above:
        raise DescriptionError(f"{where}: expected a number above {above:g}")
    if at_least is not None and not value >= at_least:
        raise DescriptionError(f"{where}: expected a number of at least {at_least:g}")
    return float(value)


def _on_off(where: str, value: Any) -> bool:
    """``on`` / ``off`` (YAML reads them as booleans; the texts are accepted too)."""
    if isinstance(value, bool):
        return value
    if value in ("on", "off"):
        return value == "on"
    raise DescriptionError(f"{where}: on or off")


def _water(where: str, data: Any, mode: str) -> dict:
    """The ``water`` section of a cell: a hot-water emitter fed by a boiler that pauses (``simulation/water.py``).
    Returns the validated mapping with its defaults filled."""
    if mode != "HEAT":
        raise DescriptionError(f"{where}: a hot-water emitter is a HEAT cell")
    spec = _check_keys(where, data, {"emitter", "supply_c", "cool_tau_s", "pump_during_pause", "boiler"},
                       {"heat_lag_s", "idle_c", "sensor"})
    if spec["emitter"] not in WATER_EMITTERS:
        raise DescriptionError(f"{where}.emitter: one of {list(WATER_EMITTERS)}")
    boiler = spec["boiler"]
    if not isinstance(boiler, dict) or boiler.get("kind") not in BOILER_KINDS:
        raise DescriptionError(f"{where}.boiler.kind: one of {list(BOILER_KINDS)}")
    bwhere = f"{where}.boiler"
    if boiler["kind"] == "anticycle":
        _check_keys(bwhere, boiler, {"kind", "run_min", "lockout_min"}, set())
        boiler_out = {"kind": "anticycle", "run_min": _number(f"{bwhere}.run_min", boiler["run_min"], above=0),
                      "lockout_min": _number(f"{bwhere}.lockout_min", boiler["lockout_min"], above=0)}
    else:
        _check_keys(bwhere, boiler, {"kind", "threshold_w", "other_load_w", "activation_delay_s"}, {"min_off_s"})
        boiler_out = {"kind": "vt_threshold",
                      "threshold_w": _number(f"{bwhere}.threshold_w", boiler["threshold_w"], above=0),
                      "other_load_w": _number(f"{bwhere}.other_load_w", boiler["other_load_w"], at_least=0),
                      "activation_delay_s": _number(f"{bwhere}.activation_delay_s", boiler["activation_delay_s"],
                                                    at_least=0),
                      "min_off_s": _number(f"{bwhere}.min_off_s", boiler.get("min_off_s", 0.0), at_least=0)}
    sensor = _check_keys(f"{where}.sensor", spec.get("sensor") or {}, set(), {"resolution_c", "min_interval_s"})
    return {
        "emitter": spec["emitter"],
        "supply_c": _number(f"{where}.supply_c", spec["supply_c"]),
        "heat_lag_s": _number(f"{where}.heat_lag_s", spec.get("heat_lag_s", 120.0), above=0),
        "cool_tau_s": _number(f"{where}.cool_tau_s", spec["cool_tau_s"], above=0),
        "idle_c": _number(f"{where}.idle_c", spec.get("idle_c", 20.0)),
        "pump_during_pause": _on_off(f"{where}.pump_during_pause", spec["pump_during_pause"]),
        "boiler": boiler_out,
        "sensor": {"resolution_c": _number(f"{where}.sensor.resolution_c", sensor.get("resolution_c", 0.5), above=0),
                   "min_interval_s": _number(f"{where}.sensor.min_interval_s", sensor.get("min_interval_s", 30.0),
                                             at_least=0)},
    }


def _cell(name: str, data: Any, arm_names: set[str]) -> CellSpec:
    where = f"cells.{name}"
    _check_name(where, name)
    spec = _check_keys(where, data, CELL_REQUIRED, CELL_OPTIONAL)
    for key in ("plant", "emitter", "sensor", "actuator"):
        if not isinstance(spec[key], str):
            raise DescriptionError(f"{where}.{key}: expected a catalog name")
    mode = str(spec.get("mode", "HEAT"))
    if mode not in ("HEAT", "COOL"):
        raise DescriptionError(f"{where}.mode: HEAT or COOL")
    outdoor = _outdoor(f"{where}.outdoor", spec["outdoor"])
    setpoint = _check_keys(f"{where}.setpoint", spec["setpoint"], {"daily"}, set())
    if not isinstance(setpoint["daily"], list) or not setpoint["daily"]:
        raise DescriptionError(f"{where}.setpoint.daily: expected a non-empty list")
    for i, item in enumerate(setpoint["daily"]):
        _check_keys(f"{where}.setpoint.daily[{i}]", item, {"at", "c"}, set())
        if not isinstance(item["at"], str) or not isinstance(item["c"], (int, float)):
            raise DescriptionError(f"{where}.setpoint.daily[{i}]: at is a quoted \"HH:MM\" text, c a number")
    start = _check_keys(f"{where}.start", spec.get("start") or {}, set(), {"learning_start"})
    if start.get("learning_start", "bootstrap") not in LEARNING_STARTS:
        raise DescriptionError(f"{where}.start.learning_start: one of {list(LEARNING_STARTS)}")
    legacy = _check_keys(f"{where}.legacy", spec.get("legacy") or {}, set(),
                         {"noise_stream_key", "queue_marks_h", "note"})
    services, plant_changes = _events(f"{where}.events", spec.get("events"), arm_names)
    water = _water(f"{where}.water", spec["water"], mode) if spec.get("water") is not None else {}
    return CellSpec(name=name, plant=spec["plant"], emitter=spec["emitter"], sensor=spec["sensor"],
                    actuator=spec["actuator"], outdoor=dict(outdoor), setpoint=dict(setpoint), mode=mode,
                    start=dict(start), legacy=dict(legacy), note=str(spec.get("note", "")),
                    options=_options(f"{where}.options", spec.get("options")),
                    events=services, plant_changes=plant_changes, water=water)
