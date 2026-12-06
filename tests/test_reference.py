"""Reference search helpers on synthetic responses (no simulation)."""

from __future__ import annotations

import math

import numpy as np
import pytest

import json
import sys

from vtbench.reference import (
    ReferenceError,
    RunPool,
    _best_regulation,
    _fixed_point,
    plateau_start,
    ratio_spread,
    window_rate_per_h,
)
from vtbench.simulation.spec import EmitterSpec, RoomSpec
from vtbench.simulation.thermal_plant import ThermalPlant


def test_ratio_spread_counts_a_still_room_as_infinite():
    out = ratio_spread([0.8, 1.2, None, 1.0])
    assert out["n"] == 4 and out["max"] is None and out["min"] == 0.8
    assert out["median"] == pytest.approx(1.1)
    assert ratio_spread([])["median"] is None


def _point(k: float, statistic: float | None) -> dict:
    return {"kint": k, "fixed_point_ratio": statistic, "n_windows": 0 if statistic is None else 10, "spread": {}}


def test_fixed_point_brackets_then_bisects_log_kint():
    root = 0.37
    calls = []

    def evaluate(ks):
        calls.extend(ks)
        return {k: _point(k, (root / k) ** 0.9) for k in ks}

    out = _fixed_point(evaluate, 0.9, 2.0, 8)
    assert out["bracketed"] and len(calls) == 8
    assert out["value"] == pytest.approx(root, rel=1e-6)    # exact power law: the interpolation is exact
    lo, hi = out["bracket"]
    assert lo < root < hi and hi / lo <= 2.0 ** 0.25 + 1e-12


def test_fixed_point_without_windows_counts_as_kint_too_high():
    out = _fixed_point(lambda ks: {k: _point(k, None if k > 1.0 else (0.5 / k)) for k in ks}, 2.0, 2.0, 8)
    assert out["bracketed"] and out["value"] == pytest.approx(0.5, rel=1e-6)


def _curve_point(k, lateness, overshoot, rms=0.1):
    return {"kint": k, "factor": None, "lateness_min": lateness, "overshoot": overshoot, "rms": rms,
            "steady_error": 0.0, "n_rises": 4, "median_ratio": 1.0, "n_windows": 10}


def test_best_regulation_is_the_plateau_start_within_overshoot_and_grid_extension():
    def evaluate(ks):
        return {k: _curve_point(k, 100.0 / k, 0.1 * k) for k in ks}

    settings = {"factors": [0.5, 1.0, 1.4], "extend": 2, "overshoot_max_c": 0.15, "plateau_tolerance": 0.10}
    out = _best_regulation(evaluate, 1.0, settings)
    # overshoot 0.1 k <= 0.15 -> k <= 1.5; lateness falls with k: the minimal lateness is at the largest feasible
    # Kint (1.4, lateness 71.4); the grid is extended once upwards (1.98 is infeasible). Plateau: lateness <= 78.6,
    # first reached at 1.4 (the next lower point, 1.0, is at 100).
    assert out["min_lateness_kint"] == pytest.approx(1.4) and out["extensions"] == 1
    assert out["value"] == pytest.approx(1.4) and not out["at_grid_end"]
    assert [round(p["kint"], 3) for p in out["curve"]] == [0.5, 1.0, 1.4, round(1.4 * math.sqrt(2), 3)]


def test_plateau_start_is_the_smallest_kint_within_the_tolerance_of_the_minimal_lateness():
    rows = [_curve_point(0.5, 120.0, 0.0), _curve_point(0.9, 69.0, 0.05), _curve_point(1.2, 67.0, 0.08),
            _curve_point(1.5, 66.5, 0.12), _curve_point(2.0, 60.0, 0.30)]
    start, fastest = plateau_start(rows, 0.15, 0.10)
    # 2.0 is infeasible (overshoot); minimal feasible lateness 66.5 at 1.5; threshold 73.15: 0.9 is the plateau start
    assert fastest["kint"] == 1.5 and start["kint"] == 0.9
    assert plateau_start([_curve_point(1.0, 50.0, 0.5)], 0.15, 0.10) == (None, None)

    def evaluate(ks):
        table = {round(p["kint"], 6): p for p in rows}
        return {k: table.get(round(k, 6)) or _curve_point(k, 150.0, 0.0) for k in ks}

    out = _best_regulation(evaluate, 1.0, {"factors": [0.5, 0.9, 1.2, 1.5, 2.0], "extend": 2,
                                           "overshoot_max_c": 0.15, "plateau_tolerance": 0.10})
    assert out["value"] == 0.9 and out["min_lateness_kint"] == 1.5 and out["min_lateness_min"] == 66.5
    assert out["extensions"] == 0 and not out["at_grid_end"]


def test_window_rate_is_the_step_response_of_the_plant():
    room = RoomSpec(kind="two_node", heater_power_w=1500.0, air_capacity_j_per_c=2.0e5, air_outdoor_w_per_c=10.0,
                    mass_capacity_j_per_c=5.0e6, air_mass_w_per_c=40.0, mass_outdoor_w_per_c=8.0)
    emitter = EmitterSpec(delay_s=70.0, lags_s=(520.0,))
    plant = ThermalPlant(room, emitter, 1)
    plant.init_steady(10.0, 10.0, 0.0)          # no loss to hold: a full-power command is a step of full power
    plant.switch_on = True
    t, air0 = 0.0, plant.air
    for _ in range(30):
        plant.step(60.0, 10.0, 0.0)
    rate = (plant.air - air0) / 0.5
    assert window_rate_per_h(room, emitter, 30.0) == pytest.approx(rate, rel=1e-9)
    assert window_rate_per_h(room, emitter, 1.0) == 0.0                         # still within the emitter delay
    assert 0 < rate < 3600.0 * 1500.0 / 2.0e5                                   # below the air node's rate a
    assert np.isfinite(rate)


def _pool(tmp_path, code: str, timeout_s: float = 60.0) -> RunPool:
    pool = RunPool([], 2, run_root=tmp_path, context={}, min_free_mb=None, report=lambda _m: None,
                   timeout_s=timeout_s)
    pool.command = [sys.executable, "-c", code]
    return pool


def test_a_dead_run_process_is_recorded_with_its_exit_code_and_the_batch_ends(tmp_path):
    """A run process killed by a signal fails its run (error.json with the exit code); the other run of the batch
    finishes; then the pool raises instead of waiting."""
    pool = _pool(tmp_path, "import os, signal, sys; 'die' in sys.argv[1] and os.kill(os.getpid(), signal.SIGKILL)")
    items = []
    for name in ("die", "live"):
        (tmp_path / name).mkdir()
        items.append((tmp_path / name, {"kind": "run"}))
    with pytest.raises(ReferenceError, match="1 reference runs failed.*exited with code -9"):
        pool._execute(items)
    error = json.loads((tmp_path / "die" / "error.json").read_text())
    assert error["exit_code"] == -9 and "exited with code -9" in error["error"]
    assert not (tmp_path / "live" / "error.json").exists() and pool.executed == 1


def test_a_run_process_past_the_timeout_is_killed_and_recorded(tmp_path):
    pool = _pool(tmp_path, "import time; time.sleep(30)", timeout_s=0.5)
    (tmp_path / "slow").mkdir()
    with pytest.raises(ReferenceError, match="timeout"):
        pool._execute([(tmp_path / "slow", {"kind": "run"})])
    assert json.loads((tmp_path / "slow" / "error.json").read_text())["exit_code"] is None


def test_fixed_point_ratio_follows_the_arm_rule():
    from vtbench.reference import fixed_point_ratio

    windows = [{"ratio": 4.0, "ratio_bounded": 2.0}, {"ratio": 0.9, "ratio_bounded": 0.9},
               {"ratio": 0.8, "ratio_bounded": 0.8}]
    assert fixed_point_ratio("bounded_step", windows) == pytest.approx(0.9)
    assert fixed_point_ratio("weighted_mean", windows) == pytest.approx((2.0 * 0.9 * 0.8) ** (1.0 / 3.0))
    assert fixed_point_ratio("weighted_mean", []) is None
