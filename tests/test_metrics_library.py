"""Library metrics on synthetic recordings (no simulation)."""

from __future__ import annotations

import numpy as np
import pytest

from vtbench.metrics import LIBRARY, MissingChannel, RunData
from vtbench.metrics.signals import crossings, hold_on_grid, minutes_since_change

H = 3600.0
CALC_FIELDS = ("t", "b", "a", "b_ok_count", "on_percent", "ki", "integral", "integral_mode")


def make_run(hours: float = 48.0, air=None, setpoint=None, calc: dict | None = None, mode: str = "HEAT",
             record_extra: dict | None = None) -> RunData:
    grid_t = np.arange(0.0, hours * H + 1e-9, 60.0)
    n = len(grid_t)
    air = np.full(n, 20.0) if air is None else np.asarray(air, float)
    setpoint = np.full(n, 20.0) if setpoint is None else np.asarray(setpoint, float)
    calc = calc or {}
    t = calc.get("t", np.arange(0.0, hours * H, 600.0))
    columns = [np.asarray(calc.get(name, np.zeros(len(t))), float) for name in CALC_FIELDS[1:]]
    arrays = {"grid_t": grid_t, "grid_air": air.astype(np.float32), "grid_setpoint": setpoint.astype(np.float32),
              "calc": np.column_stack([t, *columns]), "calc_fields": np.asarray(CALC_FIELDS)}
    record = {"run": "arm/cell/seed_1", "arm": "arm", "cell": "cell", "seed": 1,
              "spec": {"duration_s": hours * H, "mode": mode, "start_local": "06:00"},
              "truth": {"a": 0.04, "b": 0.0005}, "codes": {"integral_mode": {"I:RUN": 0, "I:OVERRIDE(guard_cut)": 1}},
              "setpoint_changes": [[0.0, float(setpoint[0])]], "algorithm": {"deadband_c": 0.05, "first_stable_h": 10.0},
              "probes": {}}
    record.update(record_extra or {})
    return RunData(record, arrays, calc_states={"guard_cut": ("integral_mode", "I:OVERRIDE(guard_cut)")})


def call(name: str, run: RunData, **params):
    fn = LIBRARY.metrics[name]
    run.require(fn.requires(params))
    return fn.func(run, **params)


def test_signal_helpers():
    t = np.array([0.0, 10.0, 20.0])
    assert list(hold_on_grid(t, np.array([1.0, 2.0, 3.0]), np.array([-5.0, 0.0, 15.0, 30.0]))) == [1.0, 1.0, 2.0, 3.0]
    assert list(minutes_since_change(np.array([20.0, 20.0, 18.0, 18.0, 18.0]))) == [0, 1, 0, 1, 2]
    assert crossings(np.array([0.0, 0.02, -0.005, -0.02, 0.02]), 0.01) == 2


def test_model_accuracy_and_drift_time():
    t = np.array([0.0, 10 * H, 20 * H])
    b = np.array([0.0004, 0.00045, 0.0005])         # rel -0.2 until 10 h, -0.1 until 20 h, then 0
    run = make_run(hours=30.0, calc={"t": t, "b": b})
    out = call("model_accuracy", run, parameter="b", from_h=0, to_h=30)
    assert out["final_rel"] == 0.0 and out["changes"] == 2
    assert out["rel_mean"] == pytest.approx((-0.2 * 10 - 0.1 * 10) / 30)
    assert out["abs_rel_mean"] == pytest.approx(-out["rel_mean"])
    drift = call("drift_time", run, parameter="b", change_h=5.0, near=0.15)
    assert drift["first_h"] == pytest.approx(5.0) and drift["stay_h"] == pytest.approx(5.0)
    assert drift["censored_h"] == pytest.approx(25.0)
    # A window that starts after the end of the run has no values (a short run of a bench with a later window)
    empty = call("model_accuracy", run, parameter="b", from_h=72, to_h=None)
    assert empty["abs_rel_mean"] is None and empty["final_rel"] is None and empty["published_share"] == 0.0


def test_learning_timings_censored_when_never():
    t = np.arange(0.0, 24 * H, 600.0)
    ok = (t >= 3 * H).astype(float)
    run = make_run(hours=24.0, calc={"t": t, "b_ok_count": ok}, record_extra={"algorithm": {"first_stable_h": None,
                                                                                            "deadband_c": 0.05}})
    out = call("learning_timings", run)
    assert out["first_published_h"] == 3.0 and out["stage_end_h"] is None and out["stage_end_censored_h"] == 24.0
    with pytest.raises(MissingChannel):
        call("learning_timings", run, response_model_channel="calc.response_model")


def _day_program(hours: float):
    """Setpoint 20 C from 06:00 (t = 0) to 22:00, 18 C at night; the air follows 20 min late with an offset."""
    t = np.arange(0.0, hours * H + 1e-9, 60.0)
    sp = np.where(((t / H) % 24.0) < 16.0, 20.0, 18.0)
    air = np.roll(sp, 20) + 0.02
    air[:20] = sp[:20] + 0.02
    changes = [[0.0, 20.0]] + [[float(t[i]), float(sp[i])] for i in range(1, len(t)) if sp[i] != sp[i - 1]]
    return t, sp, air, changes


def test_settled_regulation_windows():
    t, sp, air, changes = _day_program(72.0)
    run = make_run(hours=72.0, air=air, setpoint=sp, record_extra={"setpoint_changes": changes})
    out = call("settled_regulation", run, from_h=12.0)
    assert out["n_windows"] == 5                     # after the changes at 16, 24, 40, 48 and 64 h
    assert out["mean_err"] == pytest.approx(0.02, abs=1e-6)
    assert out["rms"] == pytest.approx(0.02, abs=1e-6) and out["swing"] == pytest.approx(0.0, abs=1e-6)
    never = make_run(hours=72.0, air=air, setpoint=sp, record_extra={
        "setpoint_changes": changes, "algorithm": {"deadband_c": 0.05, "first_stable_h": None}})
    assert call("settled_regulation", never, from_h=12.0)["n_windows"] == 0


def test_comfort_grid_b_overshoot_and_cut_undershoot():
    hours = 95.0                                     # rises at 24, 48 and 72 h (06:00)
    t, sp, _air, _ = _day_program(hours)
    air = sp.copy()
    rise = np.flatnonzero((t >= 72 * H) & (np.r_[False, np.diff(sp) > 0.9]))[0]       # 06:00 of day 4
    air[rise:rise + 30] = 19.5                       # arrives after 30 min
    air[rise + 30:rise + 90] = 20.3                  # then overshoots 0.3 C for an hour
    ct = np.arange(0.0, hours * H, 600.0)
    mode = np.where((ct >= 80 * H) & (ct < 81 * H), 1.0, 0.0)     # a guard cut from 80 h to 81 h
    air[(t >= 81 * H) & (t < 82 * H)] = sp[(t >= 81 * H) & (t < 82 * H)] - 0.25
    run = make_run(hours=hours, air=air, setpoint=sp, calc={"t": ct, "integral_mode": mode})
    out = call("comfort_grid_b", run, from_h=72.0, to_h=None)
    assert out["n_rises"] == 1 and out["overshoot"] == pytest.approx(0.3, abs=1e-5)
    assert out["lateness_min"] == 30.0
    assert out["n_cuts"] == 1 and out["cut_undershoot"] == pytest.approx(-0.25, abs=1e-5)
    early = call("comfort_grid_b", run, from_h=48.0, to_h=72.0)
    assert early["n_rises"] == 1 and early["overshoot"] == 0.0 and early["n_cuts"] == 0
    assert early["cut_undershoot"] is None
    # COOL: the same excursions mirrored about the setpoint read the same
    cool = make_run(hours=hours, air=-air, setpoint=-sp, calc={"t": ct, "integral_mode": mode}, mode="COOL")
    assert call("comfort_grid_b", cool, from_h=72.0, to_h=None) == out


def test_b_episode_counters():
    run = make_run(record_extra={"probes": {"estimator_state": {"end": {
        "b_episodes": [[1.0, 10, 5], [2.0, 4, 0], [3.0, 0, 0]], "b_held": 2}}}})
    out = call("b_episode_counters", run)
    assert out["count"] == 3 and out["seen"] == 14 and out["dropped"] == 5
    assert out["dropped_share_overall"] == pytest.approx(5 / 14) and out["dropped_share_mean"] == pytest.approx(0.25)
    assert out["cut_share"] == 0.5 and out["seen_per_episode"] == pytest.approx(14 / 3) and out["held_end"] == 2
    empty = make_run(record_extra={"probes": {"estimator_state": {"end": {}}}})
    assert call("b_episode_counters", empty)["dropped_share_mean"] is None


def test_pulse_comfort_and_calibration_outcome():
    t = np.arange(0.0, 24 * H + 1e-9, 60.0)
    sp = np.full(len(t), 20.0)
    air = sp.copy()
    air[(t >= 2 * H) & (t < 2.5 * H)] = 20.4        # pulse 1: 0.4 C above
    air[(t >= 6 * H) & (t < 6.5 * H)] = 19.3        # pulse 2: 0.7 C below
    run = make_run(hours=24.0, air=air, setpoint=sp, record_extra={"probes": {
        "pulses": [[2 * H, 2.2 * H], [6 * H, 6.2 * H]],
        "calibration": {"requested_s": H, "finished_s": 7 * H, "outcome": "applied", "pulses": 2,
                        "applied": ["a", "response_model"]}}})
    out = call("pulse_comfort", run, after_min=30.0)
    assert out["count"] == 2 and out["max_above_c"] == pytest.approx(0.4, abs=1e-5)
    assert out["max_below_c"] == pytest.approx(0.7, abs=1e-5) and out["minutes_above"] == 30
    cal = call("calibration_outcome", run)
    assert cal["duration_h"] == 6.0 and cal["applied_a"] and cal["applied_response_model"] and cal["pulses"] == 2


def test_missing_channels_are_errors():
    run = make_run()
    with pytest.raises(MissingChannel):
        call("pulse_comfort", run)
    with pytest.raises(MissingChannel):
        run.channel("calc.not_recorded")
    assert run.channel("state.guard_cut").dtype == bool


def _without_integral(run: RunData) -> RunData:
    """The same run as an algorithm without integral, deadband or learning stage records it (no ki, integral)."""
    keep = [i for i, name in enumerate(CALC_FIELDS) if name not in ("ki", "integral")]
    arrays = {**run.arrays, "calc": run.arrays["calc"][:, keep],
              "calc_fields": np.asarray([CALC_FIELDS[i] for i in keep])}
    record = {**run.record, "algorithm": {}}
    return RunData(record, arrays)


def test_settled_regulation_without_integral_deadband_or_stage():
    t, sp, air, changes = _day_program(72.0)
    run = _without_integral(make_run(hours=72.0, air=air, setpoint=sp, record_extra={"setpoint_changes": changes}))
    with pytest.raises(MissingChannel):
        call("settled_regulation", run, from_h=12.0)
    out = call("settled_regulation", run, from_h=12.0, deadband=0.05, stage_end=None, integral_terms=False)
    assert out["n_windows"] == 5 and out["rms"] == pytest.approx(0.02, abs=1e-6)
    assert out["ki_integral_range"] is None and out["cmd_std"] is not None


def test_comfort_grid_b_without_cut_state():
    hours = 95.0
    t, sp, _air, _ = _day_program(hours)
    run = _without_integral(make_run(hours=hours, air=sp.copy(), setpoint=sp))
    out = call("comfort_grid_b", run, from_h=72.0, to_h=None, cut_state=None)
    assert out["n_rises"] == 1 and out["n_cuts"] == 0 and out["cut_undershoot"] is None


def test_coefficient_tracking():
    t = np.array([0.0, 2 * H, 5 * H, 7 * H, 9 * H])
    kext = np.array([0.06, 0.016, 0.009, 0.0125, 0.011])   # x6, x1.6, x0.9, x1.25, x1.1 of 0.01
    run = make_run(hours=10.0, calc={"t": t}, record_extra={"algorithm": {"reference": {"kext": 0.01}}})
    run.arrays["calc"] = np.column_stack([run.arrays["calc"], kext[np.searchsorted(t, run.arrays["calc"][:, 0],
                                                                                    side="right") - 1]])
    run.arrays["calc_fields"] = np.asarray(CALC_FIELDS + ("kext",))
    run = RunData(run.record, run.arrays)
    out = call("coefficient_tracking", run, channel="calc.kext", reference="record.algorithm.reference.kext")
    assert out["settle_h"] == pytest.approx(9.0) and out["settle_censored_h"] == pytest.approx(9.0)   # 1.25 at 7 h
    assert out["max_ratio"] == pytest.approx(6.0) and out["min_ratio"] == pytest.approx(0.9)
    assert out["final_ratio"] == pytest.approx(1.1)
    wide = call("coefficient_tracking", run, channel="calc.kext", reference="record.algorithm.reference.kext",
                band=0.7, from_h=2.0)
    assert wide["settle_h"] == 0.0
    early = call("coefficient_tracking", run, channel="calc.kext", reference="record.algorithm.reference.kext",
                 to_h=6.0)
    assert early["settle_h"] == pytest.approx(5.0) and early["final_ratio"] == pytest.approx(0.9)
    late = call("coefficient_tracking", run, channel="calc.kext", reference="record.algorithm.reference.kext",
                to_h=8.0, band=0.1)
    assert late["settle_h"] is None and late["settle_censored_h"] == pytest.approx(8.0)


def test_coefficient_tracking_kint_references():
    t = np.array([0.0, 5 * H])
    kint = np.array([0.6, 0.5])
    run = make_run(hours=10.0, calc={"t": t}, record_extra={"algorithm": {"reference": {"kint": 0.9}}})
    run.arrays["calc"] = np.column_stack([run.arrays["calc"], kint[np.searchsorted(t, run.arrays["calc"][:, 0],
                                                                                   side="right") - 1]])
    run.arrays["calc_fields"] = np.asarray(CALC_FIELDS + ("kint",))
    run = RunData(run.record, run.arrays)
    with pytest.raises(MissingChannel, match="vtbench reference"):
        call("coefficient_tracking", run, channel="calc.kint")
    run.references = {"kint_fixed_point": 0.4, "kint_best_regulation": 1.0}
    out = call("coefficient_tracking", run, channel="calc.kint")
    assert out["reference"] == 0.4 and out["final_ratio"] == pytest.approx(1.25)
    assert out["final_ratio_best_regulation"] == pytest.approx(0.5)
    assert out["final_ratio_analytic"] == pytest.approx(0.5 / 0.9) and out["reference_analytic"] == 0.9
    assert out["abs_rel_mean_best_regulation"] == pytest.approx(0.45)
    only = call("coefficient_tracking", run, channel="calc.kint", reference="record.algorithm.reference.kint")
    assert only["reference"] == 0.9 and "final_ratio_best_regulation" not in only
