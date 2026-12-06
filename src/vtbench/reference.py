"""Reference coefficients of a bench, measured by short simulations of each cell's plant (``vtbench reference``).

For a ``vt_tpi`` bench, per cell (``docs/vt_tpi_adapter.md``, section "Kint references"):

- ``kint_fixed_point`` (reference 1, judges the learning): the Kint at which the windows ratio statistic of the
  arm's Kint rule equals 1 on the simulated plant, with that Kint held fixed: the median of the raw ratios for the
  bounded-step rule, the geometric mean of the bounded ratios for the weighted-mean rule (``fixed_point_ratio``). Each evaluation is a set of runs (one per seed) of the
  reference arm with auto-TPI off, Kext at the plant's value, the cell's setpoint program and the Kint window observer
  of the adapter: the arm's own ``AutoTpiManager`` opens and closes the windows on the room trajectory, the adapter
  recomputes the ratio of each closed window as the arm does (``record.probes.kint_windows``). Search: from the
  analytic value, steps of a factor ``expand`` until that statistic changes side, then bisection on log Kint, then
  one run at the log-linear interpolation of the last bracket; ``max_evaluations`` Kint values at most.
- ``kint_best_regulation`` (reference 2, judges the target closed-loop time): a sweep of Kint over ``factors`` of
  reference 1, auto-TPI off, Kext at the plant's value. Among the Kint whose overshoot after the setpoint rises is at
  most ``overshoot_max_c`` (comfort grid B), the minimal lateness is found (its Kint: ``kint_min_lateness``,
  reported); reference 2 is the start of the lateness plateau: the smallest of those Kint whose lateness is within
  ``plateau_tolerance`` (relative) of the minimal lateness. Beyond the plateau start a higher Kint gains little
  lateness for a stronger command. The grid is extended by one factor step (``extend`` times at most) upwards when
  the minimal lateness is at the top of the grid, downwards when the plateau start is at the bottom.
- ``kint_analytic``: ``1 / (a x T_cl)`` (the fixed point stated by the arm's rule for a first-order room), reported.
- ``kint_analytic_window``: the same with the effective heating rate of the plant over the median window duration
  (air rise of the plant, emitter delay and lags and heat to the mass included, after a full-power step held that
  long, divided by the duration), reported.
- ``kext_plant``: the plant's steady Kext, ``b / a`` (the Kext of every reference run).

The cells whose reference inputs are the same (plant, emitter, sensor, actuator, outdoor, setpoint program, arm tree,
options, seeds, duration, search settings, simulation code, environment) share one study, computed once per command
(its result also in ``<cache>/references/studies/<study key>/result.json``). The values go to ``<bench>/references.json``, which is
part of the evaluation freeze; the metrics read them as the channels ``reference.<name>`` of the runs of the cell.

The runs are not lot runs: each run's cell name is ``kint_reference`` (its noise stream depends on the seed only, so
cells with the same physics share their runs), its events are dropped and its options are those of the cell with
``tpi_coef_int``, ``tpi_coef_ext``, ``auto_tpi_mode`` and ``kint_window_observer`` overridden.

Each run is one process of its own (``python -m vtbench.reference <run folder>``; at most ``jobs`` at a time): a run
whose process dies (any exit code, a signal, the timeout) is recorded as failed with its exit code in ``error.json``,
the other runs of the batch finish, then the command stops with the list of failures. The runs are cached by their
own key (``<cache>/references/runs/<run key>/``: the run specification, the arm and dependency snapshots, the
simulation code and the environment), so a command started again resumes from the runs already done; the study values
are always recomputed from the cached runs (instant).
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import pickle
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .hashing import sha256_json
from .threads import THREAD_ENV

REFERENCES_FILE = "references.json"
REFERENCES_FORMAT = 1
REFERENCE_CELL = "kint_reference"
METHOD_VERSION = 3                # part of the study key: raise it when the search or the values change meaning
RUN_TIMEOUT_S = 1800.0            # a reference run (120 h, about 10 s) still running after this is recorded as failed
TASK_FILE, RESULT_FILE, ERROR_FILE, LOG_FILE = "task.pickle", "result.json", "error.json", "run.log"

# Search settings of the Kint references (part of the study key).
KINT_STUDY: dict[str, Any] = {
    "duration_h": 120.0,          # four morning rises (24, 48, 72, 96 h) of a day program starting at 06:00
    "fixed_point": {"expand": 2.0, "max_evaluations": 8},
    "best_regulation": {"factors": [0.354, 0.5, 0.707, 1.0, 1.414, 2.0, 2.828, 4.0], "extend": 2,
                        "overshoot_max_c": 0.15, "plateau_tolerance": 0.10},
    "comfort": {"from_h": 24.0, "burn_in_h": 24.0, "cut_state": None},
    "settled": {"from_h": 24.0, "deadband": 0.3, "stage_end": None, "integral_terms": False},
}


class ReferenceError(Exception):
    pass


# -- runs (one process each) -------------------------------------------------------------------------------------------
def _child_main(run_dir: Path) -> int:
    """Child process: the task of ``run_dir`` (``task.pickle``, written by the parent), then its result file."""
    task = pickle.loads((run_dir / TASK_FILE).read_bytes())
    try:
        from .simulation.execute import execute_run, use_import_path

        use_import_path([Path(p) for p in task["sys_path"]])
        if task["kind"] == "closed_loop_time":
            value = _closed_loop_time_min(task["config"], task["cycle_min"])
            (run_dir / RESULT_FILE).write_text(json.dumps({"closed_loop_time_min": value}), encoding="utf-8")
        else:
            from .algorithms import get_adapter

            execute_run(task["spec"], get_adapter("vt_tpi"), run_dir)
        return 0
    except Exception:  # noqa: BLE001  recorded for the parent, which stops the search
        (run_dir / ERROR_FILE).write_text(json.dumps({"error": traceback.format_exc()}), encoding="utf-8")
        return 1


def _closed_loop_time_min(config: dict, cycle_min: float) -> float:
    """The arm's closed-loop time (min) for this configuration: its own ``closed_loop_time_min`` code, with the
    heater heating time read as ``TPIHandler.init_algorithm`` reads it (in a child: the arm is importable there)."""
    from types import SimpleNamespace

    from custom_components.versatile_thermostat import const as vt_const
    from custom_components.versatile_thermostat.auto_tpi_manager import AutoTpiManager

    heating = config.get(vt_const.CONF_AUTO_TPI_HEATER_HEATING_TIME, 5)
    return float(AutoTpiManager.closed_loop_time_min.fget(
        SimpleNamespace(_heater_heating_time=heating, _cycle_min=cycle_min)))


def run_key(spec_data: dict, context: dict) -> str:
    """Cache key of a reference run: its specification (``dataclasses.asdict`` or the recorded ``spec``, without
    the store audit switch) and the code context (snapshots, simulation code, environment)."""
    data = {k: v for k, v in spec_data.items() if k != "materialise_store_writes"}
    return sha256_json({"spec": data, **context})[:16]


def summarise_run(run_dir: Path, comfort: dict, settled: dict) -> dict:
    """The learned windows and the regulation values of a finished reference run (read from its files)."""
    from .metrics import RunData
    from .metrics.library import comfort_grid_b, settled_regulation

    run = RunData.load(run_dir)
    record = run.record
    fields = record["probes"]["kint_window_fields"]
    windows = [dict(zip(fields, row)) for row in record["probes"]["kint_windows"]]
    observer = record["algorithm"]["kint_window_observer"]
    return {
        "kint": float(record["spec"]["algorithm_options"]["config"]["tpi_coef_int"]), "seed": int(record["seed"]),
        "windows": [w for w in windows if w["outcome"] == "learned"],
        "windows_crossed": sum(1 for w in windows if w["outcome"] == "crossed_setpoint"),
        "observer_learning_active_end": observer["learning_active"],
        "kint_rule": observer["kint_rule"],
        "closed_loop_time_min": observer["closed_loop_time_min"],
        "applied_kint_final": record["algorithm"]["final"]["kint"],
        "comfort": comfort_grid_b(run, **comfort), "settled": settled_regulation(run, **settled),
        "wall_s": record["wall_s"], "run_key": run_dir.name,
    }


def is_run_done(run_dir: Path) -> bool:
    return ((run_dir / "record.json").is_file() and (run_dir / "trace.npz").is_file()
            and not (run_dir / ERROR_FILE).exists())


class RunPool:
    """Reference runs, one child process each, ``jobs`` at a time; cached by run key under ``run_root``."""

    def __init__(self, sys_path: list[Path], jobs: int, *, run_root: Path, context: dict,
                 min_free_mb: float | None, report: Callable, timeout_s: float = RUN_TIMEOUT_S) -> None:
        self.sys_path = [str(p) for p in sys_path]
        self.jobs = max(1, int(jobs))
        self.run_root = run_root
        self.context = context
        self.min_free_mb = min_free_mb
        self.report = report
        self.timeout_s = timeout_s
        self.resumed = 0
        self.executed = 0
        self.command = [sys.executable, "-m", "vtbench.reference"]     # + the run folder

    def _launch(self, run_dir: Path, task: dict) -> tuple[Path, int | None, str | None]:
        """Run one task in a child process; return (folder, exit code, error) - error None when it succeeded."""
        for name in (RESULT_FILE, ERROR_FILE):
            (run_dir / name).unlink(missing_ok=True)
        (run_dir / TASK_FILE).write_bytes(pickle.dumps({**task, "sys_path": self.sys_path}))
        env = {**os.environ, **THREAD_ENV}
        with open(run_dir / LOG_FILE, "w", encoding="utf-8") as log:
            try:
                proc = subprocess.run([*self.command, str(run_dir)], stdout=log,
                                      stderr=subprocess.STDOUT, env=env, timeout=self.timeout_s)
                code = proc.returncode
            except subprocess.TimeoutExpired:
                code = None
        if code == 0:
            return run_dir, 0, None
        error = (f"run process killed after the timeout of {self.timeout_s:g} s" if code is None
                 else f"run process exited with code {code}")
        detail = None
        if (run_dir / ERROR_FILE).is_file():
            detail = json.loads((run_dir / ERROR_FILE).read_text(encoding="utf-8")).get("error")
        (run_dir / ERROR_FILE).write_text(json.dumps({"error": error, "exit_code": code, "detail": detail}),
                                          encoding="utf-8")
        return run_dir, code, error

    def _check_memory(self) -> None:
        from .runner import available_memory_mb

        if self.min_free_mb:
            free = available_memory_mb()
            if free is not None and free < self.min_free_mb:
                raise ReferenceError(f"STOP: available memory {free:.0f} MB under the floor {self.min_free_mb:.0f} MB")

    def _execute(self, items: list[tuple[Path, dict]]) -> None:
        """Launch the tasks (``jobs`` at a time); every one ends (done or failed); then raise on any failure."""
        if not items:
            return
        self._check_memory()
        failures = []
        with ThreadPoolExecutor(max_workers=self.jobs) as threads:
            for run_dir, code, error in threads.map(lambda item: self._launch(*item), items):
                if error is not None:
                    failures.append(f"{run_dir}: {error}")
                    self.report(f"  FAILED {run_dir.name}: {error}")
        self.executed += len(items) - len(failures)
        if failures:
            raise ReferenceError(f"{len(failures)} reference runs failed (error.json in each folder): "
                                 + "; ".join(failures))

    def closed_loop_time(self, config: dict, cycle_min: float) -> float:
        run_dir = self.run_root / ("closed_loop_time_" + sha256_json([config, cycle_min, self.context])[:16])
        run_dir.mkdir(parents=True, exist_ok=True)
        if not (run_dir / RESULT_FILE).is_file():
            self._execute([(run_dir, {"kind": "closed_loop_time", "config": config, "cycle_min": cycle_min})])
        return float(json.loads((run_dir / RESULT_FILE).read_text(encoding="utf-8"))["closed_loop_time_min"])

    def run(self, specs: list, comfort: dict, settled: dict) -> list[dict]:
        """The summaries of the runs of ``specs`` (cached runs are read back, the others run first)."""
        dirs, todo = [], []
        for spec in specs:
            run_dir = self.run_root / run_key(dataclasses.asdict(spec), self.context)
            dirs.append(run_dir)
            if is_run_done(run_dir):
                self.resumed += 1
            else:
                run_dir.mkdir(parents=True, exist_ok=True)
                todo.append((run_dir, {"kind": "run", "spec": spec}))
        self._execute(todo)
        results = [summarise_run(d, comfort, settled) for d in dirs]
        for r in results:
            self.report(f"  run Kint {r['kint']:.4g} seed {r['seed']}: {len(r['windows'])} windows, "
                        f"{r['wall_s']} s ({r['run_key']})")
        return results


# -- statistics -----------------------------------------------------------------------------------------------------------
def ratio_spread(ratios: list[float]) -> dict:
    """Median and spread of window ratios (a window whose room did not rise counts as an infinite ratio, as VT steps
    Kint up its maximum then)."""
    xs = np.array([math.inf if r is None else float(r) for r in ratios], float)
    # (a quantile reaching the infinite ratios is reported as None with n > 0)
    if not len(xs):
        return {"n": 0, "median": None, "q25": None, "q75": None, "min": None, "max": None}
    with np.errstate(invalid="ignore"):
        q = np.quantile(xs, [0.0, 0.25, 0.5, 0.75, 1.0], method="linear")
    clean = [None if not math.isfinite(v) else float(v) for v in q]     # None: infinite
    return {"n": int(len(xs)), "min": clean[0], "q25": clean[1], "median": clean[2], "q75": clean[3], "max": clean[4]}


def fixed_point_ratio(rule: str, windows: list[dict]) -> float | None:
    """The windows statistic whose value 1 makes the arm's Kint rule stationary: the median of the raw ratios
    (bounded-step rule: a window steps Kint up or down by a bounded factor, so Kint settles where as many windows ask
    for more as for less) or the geometric mean of the bounded ratios (weighted-mean rule: Kint is the geometric mean
    of the bounded estimates). None: infinite median (the room did not rise in most windows) or no window."""
    from .algorithms.vt_tpi import KINT_RULE_BOUNDED_STEP, KINT_RULE_WEIGHTED_MEAN

    if not windows:
        return None
    if rule == KINT_RULE_BOUNDED_STEP:
        return ratio_spread([w["ratio"] for w in windows])["median"]
    if rule == KINT_RULE_WEIGHTED_MEAN:
        return float(math.exp(np.mean([math.log(w["ratio_bounded"]) for w in windows])))
    raise ReferenceError(f"unknown Kint rule '{rule}'")


def _mean(values: list) -> float | None:
    xs = [float(v) for v in values if v is not None]
    return float(np.mean(xs)) if xs else None


def window_rate_per_h(room, emitter, duration_min: float) -> float:
    """Effective heating rate (C/h at full power) of the plant over ``duration_min``: air rise after a full-power
    step applied at t = 0 through the emitter (pure delay, lags) and the room (heat to the mass included), divided
    by the duration. Exact solution of the linear plant (``ThermalPlant`` matrices)."""
    from .simulation.thermal_plant import ThermalPlant

    plant = ThermalPlant(room, emitter, 1)
    h = duration_min * 60.0 - plant.delay_s
    if h <= 0:
        return 0.0
    xss = plant.M @ np.array([plant.power_w, 0.0, 0.0])          # deviation steady state of the full-power step
    x = xss - plant.V @ (np.exp(plant.lam * h) * (plant.Vinv @ xss))
    return float(x[plant._air_idx]) / (duration_min / 60.0)


# -- study ---------------------------------------------------------------------------------------------------------------
def _reference_spec(base, *, kint: float, kext: float, observer: bool):
    options = dict(base.algorithm_options)
    config = dict(options.get("config") or {})
    config.update(tpi_coef_int=float(kint), tpi_coef_ext=float(kext), auto_tpi_mode=False)
    options.update(config=config, kint_window_observer=observer)
    return dataclasses.replace(base, cell=REFERENCE_CELL, events=(), algorithm_options=options)


def study_inputs(description, trees, cell: str, arm: str, seeds: list[int], duration_h: float) -> tuple[dict, Any]:
    """The inputs that define the references of ``cell`` (the study key is their hash) and the base run spec."""
    from .description.cells import run_spec
    from .simulation.thermal_plant import ThermalPlant

    base = run_spec(description, arm, cell, seeds[0], duration_h)
    a, b = ThermalPlant(base.room, base.emitter, base.sign).model_truth()
    kext = abs(float(b) / float(a))
    probe = _reference_spec(base, kint=0.0, kext=kext, observer=True)
    spec_data = dataclasses.asdict(probe)
    for key in ("arm", "seed", "materialise_store_writes"):
        spec_data.pop(key)
    inputs = {
        "algorithm": description.algorithm,
        "run": spec_data,
        "seeds": [int(s) for s in seeds],
        "search": KINT_STUDY,
        "code": run_context(description, trees, arm),
        "method_version": METHOD_VERSION,
    }
    return inputs, base


def run_context(description, trees, arm: str) -> dict:
    """What a reference run depends on besides its specification: the snapshots, the simulation code, the
    environment."""
    from .freeze import environment_record, simulation_code_record

    return {"arm_snapshot": trees.arms[arm].key,
            "dependencies": {name: snap.key for name, snap in sorted(trees.dependencies.items())},
            "simulation": simulation_code_record(description.algorithm)["sha256"],
            "environment": environment_record()["distributions_sha256"]}


def _fixed_point(evaluate: Callable[[list[float]], dict], k0: float, expand: float, max_evaluations: int) -> dict:
    """Bracket then bisect log Kint on the side of the windows ratio statistic of the arm's rule (``fixed_point_ratio``
    of each point; above 1: Kint too low)."""
    points: list[dict] = []

    def g(k: float) -> dict:
        p = evaluate([k])[k]
        points.append(p)
        return p

    def side(p: dict) -> str:
        if not p["n_windows"]:
            # no learned window: the power stays saturated until the room is too close for a window: Kint too high
            return "high"
        if p["fixed_point_ratio"] is None:
            return "low"               # infinite median: the room did not rise in most windows
        return "high" if p["fixed_point_ratio"] <= 1.0 else "low"

    lo = hi = None
    k = k0
    while len(points) < max_evaluations - 1:
        p = g(k)
        if side(p) == "low":
            lo = p
            if hi is not None:
                break
            k = k * expand
        else:
            hi = p
            if lo is not None:
                break
            k = k / expand
    if lo is None or hi is None:
        return {"value": None, "bracketed": False, "points": points}
    while len(points) < max_evaluations - 1:
        p = g(math.sqrt(lo["kint"] * hi["kint"]))
        if side(p) == "low":
            lo = p
        else:
            hi = p
    m_lo = lo["fixed_point_ratio"]
    m_hi = hi["fixed_point_ratio"]
    if m_hi is None or m_lo is None or not math.isfinite(m_lo) or m_hi <= 0:
        k_star = math.sqrt(lo["kint"] * hi["kint"])
        how = "geometric mean of the bracket"
    else:
        w = math.log(m_lo) / (math.log(m_lo) - math.log(m_hi))
        k_star = math.exp(math.log(lo["kint"]) + w * (math.log(hi["kint"]) - math.log(lo["kint"])))
        how = "log-linear interpolation of the windows ratio statistic in the bracket"
    final = g(k_star)
    return {"value": k_star, "bracketed": True, "how": how, "bracket": [lo["kint"], hi["kint"]],
            "at_value": {**final["spread"], "fixed_point_ratio": final["fixed_point_ratio"]}, "points": points}


def plateau_start(rows: list[dict], overshoot_max_c: float, tolerance: float) -> tuple[dict | None, dict | None]:
    """(plateau start, minimal-lateness point) of a Kint curve: among the points whose overshoot is at most
    ``overshoot_max_c``, the minimal lateness (ties: smallest rms), then the smallest Kint whose lateness is at most
    ``(1 + tolerance)`` times that minimum."""
    feasible = sorted((p for p in rows if p["lateness_min"] is not None
                       and (p["overshoot"] is None or p["overshoot"] <= overshoot_max_c)), key=lambda p: p["kint"])
    if not feasible:
        return None, None
    fastest = min(feasible, key=lambda p: (p["lateness_min"], p["rms"] if p["rms"] is not None else math.inf))
    threshold = fastest["lateness_min"] * (1.0 + tolerance)
    start = next(p for p in feasible if p["lateness_min"] <= threshold)
    return start, fastest


def _best_regulation(evaluate: Callable[[list[float]], dict], k_ref: float, settings: dict) -> dict:
    factors = sorted(float(f) for f in settings["factors"])
    limit = float(settings["overshoot_max_c"])
    tolerance = float(settings["plateau_tolerance"])
    curve: dict[float, dict] = dict(evaluate([k_ref * f for f in factors]))
    extensions = 0

    def points() -> tuple[dict | None, dict | None, list[dict]]:
        rows = sorted(curve.values(), key=lambda p: p["kint"])
        start, fastest = plateau_start(rows, limit, tolerance)
        return start, fastest, rows

    start, fastest, rows = points()
    step = math.sqrt(2.0)
    while start is not None and extensions < int(settings["extend"]):
        ks = [p["kint"] for p in rows]
        if fastest["kint"] == max(ks):
            new = max(ks) * step
        elif start["kint"] == min(ks):
            new = min(ks) / step
        else:
            break
        curve.update(evaluate([new]))
        extensions += 1
        start, fastest, rows = points()
    ends = (min(p["kint"] for p in rows), max(p["kint"] for p in rows))
    return {"value": None if start is None else start["kint"],
            "min_lateness_kint": None if fastest is None else fastest["kint"],
            "min_lateness_min": None if fastest is None else fastest["lateness_min"],
            "at_grid_end": start is not None and (start["kint"] == ends[0] or fastest["kint"] == ends[1]),
            "extensions": extensions,
            "criterion": (f"plateau start: smallest Kint with lateness_min within {tolerance:g} (relative) of the "
                          f"minimal lateness_min, among the Kint with overshoot <= {limit} C (minimal lateness ties: "
                          f"smallest rms)"),
            "curve": [{k: p[k] for k in ("kint", "factor", "lateness_min", "overshoot", "rms", "steady_error",
                                         "n_rises", "median_ratio", "n_windows")} for p in rows]}


def run_study(inputs: dict, base, pool: RunPool, report: Callable) -> dict:
    """The Kint references of one study (its runs: cached by run key in the pool)."""
    from .simulation.thermal_plant import ThermalPlant

    seeds = inputs["seeds"]
    settings = inputs["search"]
    a, b = ThermalPlant(base.room, base.emitter, base.sign).model_truth()
    kext = abs(float(b) / float(a))
    a_per_h = abs(float(a)) * 60.0
    t_cl = pool.closed_loop_time(dict(base.algorithm_options.get("config") or {}), base.actuator.cycle_min)
    k_analytic = 1.0 / (a_per_h * t_cl / 60.0)
    report(f"  closed-loop time {t_cl:g} min, analytic Kint {k_analytic:.4g}, plant Kext {kext:.5g}")
    cache: dict[float, dict] = {}
    k_ref: list[float] = []

    def evaluate(kints: list[float]) -> dict[float, dict]:
        todo = [k for k in kints if k not in cache]
        specs = [dataclasses.replace(_reference_spec(base, kint=k, kext=kext, observer=True), seed=seed)
                 for k in todo for seed in seeds]
        if specs:
            report(f"  Kint {', '.join(f'{k:.4g}' for k in todo)} ({len(specs)} runs)")
        results = pool.run(specs, settings["comfort"], settings["settled"]) if specs else []
        for k in todo:
            runs = [r for r in results if r["kint"] == k]
            if any(r["closed_loop_time_min"] != t_cl for r in runs):
                raise ReferenceError(f"the observer's closed-loop time differs from {t_cl} min")
            windows = [w for r in runs for w in r["windows"]]
            rules = {r["kint_rule"] for r in runs}
            if len(rules) != 1:
                raise ReferenceError(f"the reference runs disagree on the arm's Kint rule: {sorted(rules)}")
            rule = rules.pop()
            spread = ratio_spread([w["ratio"] for w in windows])
            cache[k] = {
                "kint": k, "factor": (k / k_ref[0]) if k_ref else None, "kint_rule": rule,
                "spread": spread, "median_ratio": spread["median"], "n_windows": spread["n"],
                "fixed_point_ratio": fixed_point_ratio(rule, windows),
                "windows_crossed": sum(r["windows_crossed"] for r in runs),
                "lateness_min": _mean([r["comfort"]["lateness_min"] for r in runs]),
                "overshoot": _mean([r["comfort"]["overshoot"] for r in runs]),
                "steady_error": _mean([r["comfort"]["steady_error"] for r in runs]),
                "n_rises": sum(r["comfort"]["n_rises"] for r in runs),
                "rms": _mean([r["settled"]["rms"] for r in runs]),
                "window_min_median": (float(np.median([w["elapsed_min"] for r in runs for w in r["windows"]]))
                                      if spread["n"] else None),
                # the observer's Kint step equals the step recomputed with the arm's rule (same window values as the product)
                "product_step_check": max([abs(w["kint_after"] / w["kint_before"] - w["step_expected"])
                                           for r in runs for w in r["windows"]] or [0.0]),
                "observer_session_ended": any(not r["observer_learning_active_end"] for r in runs),
                "applied_kint_final": sorted({r["applied_kint_final"] for r in runs}),
                "run_keys": [r["run_key"] for r in runs],
                # seed, start (h), duration (min), start and end room temperature, ratio
                "windows": [[r["seed"], round(w["t_start"] / 3600.0, 3), round(w["elapsed_min"], 2),
                             round(w["start_temp"], 3), round(w["end_temp"], 3), w["ratio"]]
                            for r in runs for w in r["windows"]],
            }
        return {k: cache[k] for k in kints}

    fp = settings["fixed_point"]
    fixed = _fixed_point(evaluate, k_analytic, float(fp["expand"]), int(fp["max_evaluations"]))
    if fixed["value"] is None:
        raise ReferenceError("the Kint fixed point could not be bracketed within the evaluation budget")
    k_ref.append(fixed["value"])
    for p in cache.values():
        p["factor"] = p["kint"] / fixed["value"]
    best = _best_regulation(evaluate, fixed["value"], settings["best_regulation"])
    window_min = cache[fixed["value"]]["window_min_median"]
    rate = window_rate_per_h(base.room, base.emitter, window_min) if window_min else None
    k_window = 1.0 / (rate * t_cl / 60.0) if rate else None
    return {
        "values": {"kint_fixed_point": fixed["value"], "kint_best_regulation": best["value"],
                   "kint_min_lateness": best["min_lateness_kint"], "kint_analytic": k_analytic, "kint_analytic_window": k_window, "kext_plant": kext},
        "fixed_point": {**fixed, "points": [p["kint"] for p in fixed["points"]]},
        "best_regulation": best,
        "analytic": {"a_per_h": a_per_h, "closed_loop_time_min": t_cl, "window_min": window_min,
                     "window_rate_per_h": rate},
        "evaluations": sorted(cache.values(), key=lambda p: p["kint"]),
        "runs": len(cache) * len(seeds),
    }


# -- bench ---------------------------------------------------------------------------------------------------------------
def read_references(folder: Path) -> dict | None:
    path = folder / REFERENCES_FILE
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def cell_reference_values(folder: Path) -> dict[str, dict]:
    """``{cell: {name: value}}`` of the bench's ``references.json`` (empty without one)."""
    data = read_references(folder)
    return {} if data is None else {c: dict(v["values"]) for c, v in data.get("cells", {}).items()}


def compute_references(description, trees, config, *, cells: list[str] | None = None, arm: str | None = None,
                       seeds: list[int] | None = None, jobs: int = 2, min_free_mb: float | None = None,
                       report: Callable = print) -> Path:
    if description.algorithm != "vt_tpi":
        raise ReferenceError(f"no references for the algorithm '{description.algorithm}' (vt_tpi only)")
    arm = arm or description.reference_arm
    if arm not in description.arms:
        raise ReferenceError(f"unknown arm '{arm}'")
    seeds = list(seeds or description.seeds)
    if not seeds:
        raise ReferenceError("no seeds: give --seeds or declare the bench's seeds")
    names = list(cells or description.cells)
    unknown = [c for c in names if c not in description.cells]
    if unknown:
        raise ReferenceError(f"unknown cells {unknown}")
    duration_h = float(KINT_STUDY["duration_h"])
    root = config.cache_dir / "references"
    path = description.folder / REFERENCES_FILE
    existing = read_references(description.folder) or {}
    out = {"format": REFERENCES_FORMAT, "cells": dict(existing.get("cells", {})),
           "studies": dict(existing.get("studies", {}))}
    pool = RunPool(trees.sys_path_for(arm), jobs, run_root=root / "runs", context=run_context(description, trees, arm),
                   min_free_mb=min_free_mb, report=report)
    computed: set[str] = set()
    for cell in names:
        inputs, base = study_inputs(description, trees, cell, arm, seeds, duration_h)
        key = sha256_json(inputs)[:16]
        if key in computed:
            report(f"cell {cell}: study {key} (computed for another cell)")
        else:
            report(f"cell {cell}: study {key}")
            study = {"inputs": inputs, **run_study(inputs, base, pool, report)}
            result_file = root / "studies" / key / "result.json"
            result_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = result_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(study, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
            tmp.replace(result_file)
            out["studies"][key] = json.loads(result_file.read_text(encoding="utf-8"))
            computed.add(key)
        out["cells"][cell] = {"study": key, "arm": arm, "values": out["studies"][key]["values"]}
    report(f"{pool.executed} runs made, {pool.resumed} read back from the cache")
    used = {v["study"] for v in out["cells"].values()}
    out["studies"] = {k: v for k, v in sorted(out["studies"].items()) if k in used}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


if __name__ == "__main__":    # a reference run in its own process (see RunPool)
    sys.exit(_child_main(Path(sys.argv[1])))
