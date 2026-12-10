"""Metrics of the library (registered on import). Each one is a pure function of the recorded channels of one run.

Times in parameters are hours from the start of the run; ``to_h: null`` means the end of the run. Temperatures of the
regulation and comfort metrics are signed by the demand: in a COOL run the air and the setpoint are mirrored, so that
an overshoot is always an excursion beyond the setpoint in the direction of the demand.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from .registry import metric
from .run_data import RunData
from .signals import (
    HOUR_S,
    MINUTE_S,
    check_minute_grid,
    crossings,
    first_time_h,
    hold_on_grid,
    minutes_since_change,
)


def _end_h(run: RunData, to_h: float | None) -> float:
    return run.duration_h if to_h is None else float(to_h)


# -- model accuracy ------------------------------------------------------------------------------------------------
# Parameters a metric compares with the plant truth: calculation channel, record path of the truth, column of the
# truth timeline (``record.truth_timeline`` rows: [t s, a, b, emitter first moment s]). The emitter lag of the
# algorithm (SmartPI: dead time + response time constant of its response model) is compared with the first moment of
# the plant's emitter response (pure delay + lags).
PARAMETERS = {
    "a": ("calc.a", "record.truth.a", 1),
    "b": ("calc.b", "record.truth.b", 2),
    "emitter_lag": ("calc.emitter_lag_s", "record.truth.emitter_first_moment_s", 3),
}


def _parameter(name: str) -> tuple[str, str, int]:
    try:
        return PARAMETERS[name]
    except KeyError:
        raise ValueError(f"unknown parameter '{name}' (known: {sorted(PARAMETERS)})") from None


def _accuracy_requires(p: dict) -> list[str]:
    channel, truth, _column = _parameter(p.get("parameter", "b"))
    return ["calc.t", channel, truth]


def _truth_on_grid(run: RunData, parameter: str, grid: np.ndarray) -> np.ndarray:
    """The plant truth of ``parameter`` at each grid time: the truth in force (``truth_timeline`` of the record, which
    follows the timed plant changes), or the truth of the record when the run has no timeline."""
    _channel, truth, column = _parameter(parameter)
    timeline = run.record.get("truth_timeline")
    if not timeline or len(timeline) < 2:
        return np.full(len(grid), float(run.channel(truth)))
    starts = np.array([float(row[0]) for row in timeline])
    values = np.array([float(row[column]) for row in timeline])
    return values[np.maximum(np.searchsorted(starts, grid, side="right") - 1, 0)]


@metric("model_accuracy", requires=_accuracy_requires)
def model_accuracy(run: RunData, *, parameter: str = "b", from_h: float = 0.0, to_h: float | None = None,
                   step_s: float = 60.0) -> dict:
    """Error of a published model parameter (``a``, ``b`` or ``emitter_lag``) relative to the plant truth in force
    (it follows the timed plant changes), on a grid from ``from_h`` to ``to_h`` (zero-order hold of the calculation
    channel): time-averaged |rel| (``abs_rel_mean``), signed (``rel_mean``), noise (``rel_std``, standard deviation of
    rel), final value (``final_rel``, ``final_abs_rel``), the number of changes of the published value on the grid
    (``changes``) and the share of the grid where a value is published (``published_share``: a NaN channel value
    means not published; the other values are over the published part, None when nothing is published)."""
    channel, _truth, _column = _parameter(parameter)
    t = run.channel("calc.t")
    values = run.channel(channel)
    grid = np.arange(float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S, float(step_s))
    held = hold_on_grid(t, values, grid)
    rel = held / _truth_on_grid(run, parameter, grid) - 1.0
    published = ~np.isnan(rel)
    share = float(np.mean(published)) if len(rel) else 0.0
    if len(rel) == 0 or not published.all():
        if not published.any():
            return {"abs_rel_mean": None, "rel_mean": None, "rel_std": None, "final_rel": None,
                    "final_abs_rel": None, "changes": 0, "published_share": share}
        rel, held = rel[published], held[published]
    return {
        "abs_rel_mean": float(np.mean(np.abs(rel))),
        "rel_mean": float(np.mean(rel)),
        "rel_std": float(np.std(rel)),
        "final_rel": float(rel[-1]),
        "final_abs_rel": float(abs(rel[-1])),
        "changes": int(np.count_nonzero(np.diff(held) != 0.0)),
        "published_share": share,
    }


def _drift_requires(p: dict) -> list[str]:
    channel, truth, _column = _parameter(p.get("parameter", "b"))
    return ["calc.t", channel, truth]


@metric("drift_time", requires=_drift_requires)
def drift_time(run: RunData, *, parameter: str = "b", change_h: float, near: float = 0.10,
               step_s: float = 60.0) -> dict:
    """After a plant change at ``change_h``: hours until the published parameter (``a``, ``b`` or ``emitter_lag``) is,
    and stays until the end of the run, within ``near`` (relative) of the new truth (``stay_h``, None when it is not
    within at the end; ``stay_censored_h``: the censoring horizon then); hours to the first entry (``first_h``); mean
    |rel| after the change (over the published part); the censoring horizon (``censored_h``). The truth of the record
    is the truth at the end of the run (after the change). An unpublished value (NaN) is never within."""
    channel, truth, _column = _parameter(parameter)
    t = run.channel("calc.t")
    values = run.channel(channel)
    truth_after = float(run.channel(truth))
    t_change = float(change_h) * HOUR_S
    grid = np.arange(t_change, run.duration_h * HOUR_S, float(step_s))
    rel = np.abs(hold_on_grid(t, values, grid) / truth_after - 1.0)
    ok = rel <= near
    if not ok[-1]:
        stay = None
    else:
        bad = np.flatnonzero(~ok)
        stay = float((bad[-1] + 1) * step_s / HOUR_S) if len(bad) else 0.0
    first = float(np.argmax(ok) * step_s / HOUR_S) if ok.any() else None
    censored = float(len(grid) * step_s / HOUR_S)
    published = ~np.isnan(rel)
    return {"stay_h": stay, "stay_censored_h": censored if stay is None else stay, "first_h": first,
            "abs_rel_after": float(np.mean(rel[published])) if published.any() else None, "censored_h": censored}


# -- learning stage timings ------------------------------------------------------------------------------------------
def _timings_requires(p: dict) -> list[str]:
    req = ["calc.t", p.get("published_channel", "calc.b_ok_count"), p.get("stage_end", "record.algorithm.first_stable_h")]
    if p.get("response_model_channel"):
        req.append(p["response_model_channel"])
    return req


@metric("learning_timings", requires=_timings_requires)
def learning_timings(run: RunData, *, published_channel: str = "calc.b_ok_count",
                     stage_end: str = "record.algorithm.first_stable_h",
                     response_model_channel: str | None = None) -> dict:
    """Hours to the first published learned value (first calculation where ``published_channel`` > 0), to the end of
    the learning stage (``stage_end``, a record value in hours, None when never; ``stage_ended`` 1 or 0) and, when a
    channel is given, to the first published response model. Each ``*_censored_h`` replaces never by the run
    duration."""
    t = run.channel("calc.t")
    hours = run.duration_h
    first = first_time_h(t, run.channel(published_channel) > 0)
    end = run.channel(stage_end)
    end = None if end is None else float(end)
    out = {"first_published_h": first, "first_published_censored_h": first if first is not None else hours,
           "stage_end_h": end, "stage_end_censored_h": end if end is not None else hours,
           "stage_ended": 0.0 if end is None else 1.0}
    if response_model_channel:
        model = first_time_h(t, run.channel(response_model_channel) > 0)
        out.update(response_model_h=model, response_model_censored_h=model if model is not None else hours)
    return out


# -- settled regulation ----------------------------------------------------------------------------------------------
SETTLED_VALUES = ("abs_mean_err", "mean_err", "rms", "p2p", "shell_share", "swing", "crossings_per_h", "cmd_std",
                  "mean_cmd", "ki_integral_range", "ki_integral_net")


def _settled_requires(p: dict) -> list[str]:
    deadband = p.get("deadband", "record.algorithm.deadband_c")
    stage_end = p.get("stage_end", "record.algorithm.first_stable_h")
    req = ["grid.t", "grid.air", "grid.setpoint", "record.setpoint_changes", "calc.t", "calc.on_percent"]
    req += [deadband] if isinstance(deadband, str) else []
    req += [stage_end] if stage_end is not None else []
    req += ["calc.ki", "calc.integral"] if p.get("integral_terms", True) else []
    return req


def settled_windows(run: RunData, *, from_h: float = 72.0, lag_min: int = 6, min_window_min: float = 60.0,
                    swing_window_min: int = 30, crossing_hysteresis_c: float = 0.01,
                    deadband: str | float = "record.algorithm.deadband_c",
                    stage_end: str | None = "record.algorithm.first_stable_h",
                    integral_terms: bool = True) -> list[dict]:
    """The settled windows of a run and their values (see ``settled_regulation``)."""
    t = run.channel("grid.t")
    check_minute_grid(t)
    air, sp = run.demand_signed("grid.air"), run.demand_signed("grid.setpoint")
    n = len(t)
    deadband_c = float(run.channel(deadband)) if isinstance(deadband, str) else float(deadband)
    if stage_end is None:
        start_s = float(from_h) * HOUR_S
    else:
        end = run.channel(stage_end)
        start_s = max(float(from_h), float(end) if end is not None else 1e9) * HOUR_S
    changes = [float(x[0]) for x in run.channel("record.setpoint_changes")]
    ends = changes[1:] + [float(t[-1]) + MINUTE_S]
    gt, on, kii_all = run.channel("calc.t"), run.channel("calc.on_percent"), None
    out = []
    for k, (t0, t1) in enumerate(zip(changes, ends)):
        if k == 0:
            continue
        i0 = int(np.searchsorted(t, t0))
        i1 = min(int(np.searchsorted(t, t1)), n)
        hit = np.flatnonzero(np.abs(air[i0:i1] - sp[i0:i1]) < deadband_c)
        if not len(hit):
            continue
        a = i0 + int(hit[0]) + int(lag_min)
        if t[min(a, n - 1)] < start_s or (i1 - a) < min_window_min:
            continue
        e = air[a:i1] - sp[a:i1]
        ta, tb = float(t[a]), float(t[i1 - 1]) + MINUTE_S
        w = {"t_h": ta / HOUR_S, "dur_h": (tb - ta) / HOUR_S, "mean_err": float(np.mean(e)),
             "abs_mean_err": float(abs(np.mean(e))), "rms": float(np.sqrt(np.mean(e ** 2))),
             "p2p": float(np.max(air[a:i1]) - np.min(air[a:i1])), "shell_share": float(np.mean(np.abs(e) >= deadband_c))}
        smooth = np.convolve(e, np.ones(swing_window_min) / swing_window_min, mode="valid")
        w["swing"] = float(np.std(smooth))
        w["crossings_per_h"] = float(crossings(smooth, crossing_hysteresis_c) / (len(smooth) / 60.0))
        gm = (gt >= ta) & (gt < tb)
        if gm.any():
            w.update(cmd_std=float(np.std(on[gm])), mean_cmd=float(np.mean(on[gm])),
                     ki_integral_range=None, ki_integral_net=None)
            if integral_terms:
                if kii_all is None:
                    kii_all = run.channel("calc.ki") * run.channel("calc.integral")
                kii = kii_all[gm]
                w.update(ki_integral_range=float(np.max(kii) - np.min(kii)), ki_integral_net=float(kii[-1] - kii[0]))
        else:
            w.update(cmd_std=None, mean_cmd=None, ki_integral_range=None, ki_integral_net=None)
        out.append(w)
    return out


@metric("settled_regulation", requires=_settled_requires)
def settled_regulation(run: RunData, **params: Any) -> dict:
    """Regulation in the settled windows. A settled window follows a setpoint change: it starts one emitter lag
    (``lag_min``) after the first minute with |air - setpoint| below the deadband, ends at the next change (or the end
    of the run), starts after max(``from_h``, end of the learning stage; never when the stage never ended) and lasts at
    least ``min_window_min``. Per window, on the true air (one-minute grid): mean error, |mean error|, RMS, peak to
    peak, share of minutes at or beyond the deadband, swing (standard deviation of the error averaged over a centred
    ``swing_window_min`` window), slow crossings per hour of that averaged error (hysteresis
    ``crossing_hysteresis_c``); on the calculations: standard deviation and mean of the command, range and net change of
    Ki x integral. Run value = median over the windows; ``n_windows``.

    ``deadband``: a record path or a number (C); ``stage_end``: a record path, or null for an algorithm without a
    learning stage (the windows start at ``from_h``); ``integral_terms: false`` for an algorithm without an integral
    (no ``calc.ki``/``calc.integral``; the Ki x integral values are None)."""
    windows = settled_windows(run, **params)
    out: dict[str, Any] = {"n_windows": len(windows)}
    for key in SETTLED_VALUES:
        xs = [w[key] for w in windows if w.get(key) is not None]
        out[key] = float(np.median(xs)) if xs else None
    return out


# -- valve moves -----------------------------------------------------------------------------------------------------
VALVE_MOVES_VALUES = ("changes_per_h", "travel_per_h", "reversals_per_h", "plug_moves_per_h", "mean_opening",
                      "mean_heat")
VALVE_WINDOWS = ("settled", "span")


def _valve_moves_requires(p: dict) -> list[str]:
    window = p.get("window", "settled")
    if window not in VALVE_WINDOWS:
        raise ValueError(f"valve_moves: window must be one of {list(VALVE_WINDOWS)}, got '{window}'")
    req = ["valve.t", "valve.command", "valve.plug", "valve.heat"]
    if window == "settled":
        req += _settled_requires({**p, "integral_terms": p.get("integral_terms", False)})
    return req


def _valve_window(t: np.ndarray, command: np.ndarray, plug: np.ndarray, heat: np.ndarray, ta: float, tb: float) -> dict:
    """Valve moves in [ta, tb) (seconds). The valve holds the state of its last move before ``ta`` at the start."""
    hours = (tb - ta) / HOUR_S
    first = max(int(np.searchsorted(t, ta, side="right")) - 1, 0)      # last move at or before ta (the first: t = 0)
    later = np.flatnonzero((t > ta) & (t < tb))
    idx = np.concatenate(([first], later)).astype(int)
    starts = np.maximum(t[idx], ta)
    ends = np.append(starts[1:], tb)
    weights = ends - starts
    command_levels, plug_levels = command[idx], plug[idx]
    delta = np.diff(command_levels)
    moved = delta[delta != 0.0]
    signs = np.sign(moved)
    plug_moved = np.diff(plug_levels) != 0.0
    return {
        "changes_per_h": float(len(moved) / hours),
        "travel_per_h": float(np.sum(np.abs(moved)) / hours),
        "reversals_per_h": float(np.sum(signs[1:] != signs[:-1]) / hours) if len(signs) > 1 else 0.0,
        "plug_moves_per_h": float(np.sum(plug_moved) / hours),
        "mean_opening": float(np.sum(command_levels * weights) / (tb - ta)),
        "mean_heat": float(np.sum(heat[idx] * weights) / (tb - ta)),
    }


@metric("valve_moves", requires=_valve_moves_requires)
def valve_moves(run: RunData, *, window: str = "settled", from_h: float | None = None, to_h: float | None = None,
                **settled_params: Any) -> dict:
    """Moves of the valve of a valve actuator, per hour, over the settled windows (``window: settled``, default: the
    windows of ``settled_regulation``, same parameters, ``from_h`` default 72) or over one span (``window: span``:
    ``from_h`` default 0 to ``to_h``, null = end of the run). The physical opening is the opening sent to the valve, after VT's opening-degree remap.
    Per window: ``changes_per_h`` (changes of the physical opening), ``travel_per_h`` (sum of their absolute
    size, percentage points of the stroke), ``reversals_per_h`` (changes of direction between two successive
    changes), ``plug_moves_per_h`` (changes of the plug position after the mechanical play; None for a valve without
    play), ``mean_opening`` (time-weighted physical opening, %) and ``mean_heat`` (time-weighted share of the heater
    power reaching the emitter, %). Needs the ``valve.*`` channels, which every valve run records. Run value = median over the windows (the span: its own values); ``n_windows``.
    ``integral_terms`` defaults to false here (the windows do not depend on it)."""
    t, command = run.channel("valve.t"), run.channel("valve.command")
    plug, heat = run.channel("valve.plug"), run.channel("valve.heat")
    if window == "span":
        spans = [(float(from_h or 0.0) * HOUR_S, _end_h(run, to_h) * HOUR_S)]
    elif window == "settled":
        if to_h is not None:
            raise ValueError("valve_moves: to_h belongs to window 'span' (the settled windows end at their own times)")
        settled_params.setdefault("integral_terms", False)
        if from_h is not None:
            settled_params["from_h"] = from_h
        found = settled_windows(run, **settled_params)
        spans = [(w["t_h"] * HOUR_S, (w["t_h"] + w["dur_h"]) * HOUR_S) for w in found]
    else:
        raise ValueError(f"valve_moves: window must be one of {list(VALVE_WINDOWS)}, got '{window}'")
    windows = [_valve_window(t, command, plug, heat, ta, tb) for ta, tb in spans if tb > ta]
    spec_play = run.record.get("spec", {}).get("actuator", {}).get("backlash_percent")
    out: dict[str, Any] = {"n_windows": len(windows)}
    for key in VALVE_MOVES_VALUES:
        xs = [w[key] for w in windows]
        out[key] = float(np.median(xs)) if xs else None
    if not spec_play:
        out["plug_moves_per_h"] = None
    return out


# -- hot water: boiler pauses ----------------------------------------------------------------------------------------
WATER_CHANNEL_NAMES = ("t", "burner", "flow", "command", "heat_w")


def _water_requires(p: dict) -> list[str]:
    return [f"water.{n}" for n in WATER_CHANNEL_NAMES]


def _segment_weights(t: np.ndarray, ta: float, tb: float) -> np.ndarray:
    """Seconds of each plant segment (row ``i`` spans ``t[i-1]``..``t[i]``, the first from 0) inside ``[ta, tb)``."""
    starts = np.concatenate(([0.0], t[:-1]))
    return np.clip(np.minimum(t, tb) - np.maximum(starts, ta), 0.0, None)


@metric("boiler_calls", requires=["record.water.burner_runs", "record.spec.duration_s"])
def boiler_calls(run: RunData, *, from_h: float = 0.0, to_h: float | None = None, short_s: float = 300.0) -> dict:
    """Burner starts of a hot-water cell (``water`` section) with a start time in ``[from_h, to_h)``: ``starts``,
    ``short_starts`` (runs that ended after less than ``short_s`` seconds; a run still on at the end of the simulation
    is never short), ``starts_per_day`` and ``on_share`` (share of the window the burner runs)."""
    runs = run.channel("record.water.burner_runs")
    end_s = float(run.channel("record.spec.duration_s"))
    ta, tb = float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S
    started = [r for r in runs if ta <= float(r[0]) < tb]
    short = [r for r in started if r[1] is not None and float(r[1]) - float(r[0]) < float(short_s)]
    on_s = sum(max(0.0, min(float(r[1] if r[1] is not None else end_s), tb) - max(float(r[0]), ta)) for r in runs)
    return {"starts": len(started), "short_starts": len(short),
            "starts_per_day": float(len(started) / ((tb - ta) / 86400.0)) if tb > ta else None,
            "on_share": float(on_s / (tb - ta)) if tb > ta else None}


@metric("opening_without_flow", requires=_water_requires)
def opening_without_flow(run: RunData, *, from_h: float = 0.0, to_h: float | None = None) -> dict:
    """Mean actuator command (the thermostat's, 0..1) of a hot-water cell, time-weighted over ``[from_h, to_h)``:
    while there is no flow in the emitter (``command_no_flow``: heat that is asked for and cannot arrive) and while
    there is flow (``command_flow``); None when the window has no such time. ``no_flow_share``: share of the window
    without flow."""
    t, flow, command = run.channel("water.t"), run.channel("water.flow"), run.channel("water.command")
    ta, tb = float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S
    w = _segment_weights(t, ta, tb)
    out: dict[str, Any] = {}
    for name, mask in (("command_no_flow", flow < 0.5), ("command_flow", flow >= 0.5)):
        total = float(np.sum(w[mask]))
        out[name] = float(np.sum(command[mask] * w[mask]) / total) if total > 0.0 else None
    out["no_flow_share"] = float(np.sum(w[flow < 0.5]) / (tb - ta)) if tb > ta else None
    return out


@metric("heat_delivered", requires=["water.t", "water.heat_w"])
def heat_delivered(run: RunData, *, from_h: float = 0.0, to_h: float | None = None) -> dict:
    """Heat input to the emitter of a hot-water cell over ``[from_h, to_h)`` (heater power x command x flow x g,
    before the emitter's lags): ``energy_kwh`` and ``mean_w``."""
    t, heat = run.channel("water.t"), run.channel("water.heat_w")
    ta, tb = float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S
    energy_ws = float(np.sum(heat * _segment_weights(t, ta, tb)))
    return {"energy_kwh": energy_ws / 3.6e6, "mean_w": energy_ws / (tb - ta) if tb > ta else None}


# -- coefficient tracking ----------------------------------------------------------------------------------------------
# Default reference of a tracked coefficient, and the other references reported beside it (name -> channel).
TRACKING_REFERENCES = {
    "calc.kext": ("record.algorithm.reference.kext", {}),
    "calc.kint": ("reference.kint_fixed_point", {"best_regulation": "reference.kint_best_regulation",
                                                 "analytic": "record.algorithm.reference.kint"}),
}


def _tracking_references(p: dict) -> tuple[str, dict]:
    channel = p.get("channel", "calc.kext")
    default, others = TRACKING_REFERENCES.get(channel, ("record.algorithm.reference.kext", {}))
    reference = p.get("reference") or default
    others = p["others"] if p.get("others") is not None else ({} if p.get("reference") else others)
    return reference, dict(others)


def _tracking_requires(p: dict) -> list[str]:
    reference, others = _tracking_references(p)
    return ["calc.t", p.get("channel", "calc.kext"), reference, *others.values()]


def _ratio_on_grid(run: RunData, channel: str, reference: str, grid: np.ndarray) -> np.ndarray:
    ref = run.channel(reference)
    if ref is None or not float(ref):
        raise ValueError(f"run {run.run_id}: reference {reference} is {ref!r}")
    return hold_on_grid(run.channel("calc.t"), run.channel(channel), grid) / float(ref)


@metric("coefficient_tracking", requires=_tracking_requires)
def coefficient_tracking(run: RunData, *, channel: str = "calc.kext", reference: str | None = None,
                         others: dict | None = None, band: float = 0.20, from_h: float = 0.0,
                         to_h: float | None = None, step_s: float = 60.0) -> dict:
    """A coefficient used by the algorithm (calculation ``channel``) against a reference value (channel ``reference``:
    a record path or a bench reference), on a grid from ``from_h`` to ``to_h`` (zero-order hold): ratio = value /
    reference. ``settle_h``: hours from ``from_h`` to the start of the last stretch within 1 +- ``band`` that lasts to
    the end of the window (0 when the ratio never leaves the band; None when it is outside at the end),
    ``settle_censored_h`` (the window length instead of None); ``min_ratio``, ``max_ratio``, ``final_ratio``;
    ``abs_rel_mean`` (time-averaged |ratio - 1|); ``reference`` (the value used).

    Defaults: ``calc.kext`` against ``record.algorithm.reference.kext`` (the plant's Kext); ``calc.kint`` against
    ``reference.kint_fixed_point`` (the fixed point of the arm's Kint learning on the plant, measured by ``vtbench
    reference``), with ``others`` = ``best_regulation`` (``reference.kint_best_regulation``) and ``analytic``
    (``record.algorithm.reference.kint``). Each other reference ``<name>`` adds ``reference_<name>``,
    ``final_ratio_<name>`` and ``abs_rel_mean_<name>``. Giving ``reference`` drops the default others."""
    reference, others = _tracking_references({"channel": channel, "reference": reference, "others": others})
    grid = np.arange(float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S, float(step_s))
    ratio = _ratio_on_grid(run, channel, reference, grid)
    inside = np.abs(ratio - 1.0) <= float(band)
    window_h = (float(len(grid)) * float(step_s)) / HOUR_S
    if not inside[-1]:
        settle_h = None
    else:
        outside = np.flatnonzero(~inside)
        settle_h = 0.0 if not len(outside) else float(grid[outside[-1] + 1] / HOUR_S - float(from_h))
    out = {
        "settle_h": settle_h,
        "settle_censored_h": window_h if settle_h is None else settle_h,
        "min_ratio": float(np.min(ratio)), "max_ratio": float(np.max(ratio)), "final_ratio": float(ratio[-1]),
        "abs_rel_mean": float(np.mean(np.abs(ratio - 1.0))),
        "reference": float(run.channel(reference)),
    }
    for name, path in others.items():
        other = _ratio_on_grid(run, channel, path, grid)
        out.update({f"reference_{name}": float(run.channel(path)), f"final_ratio_{name}": float(other[-1]),
                    f"abs_rel_mean_{name}": float(np.mean(np.abs(other - 1.0)))})
    return out


# -- comfort grid B ----------------------------------------------------------------------------------------------------
def rises(t: np.ndarray, air: np.ndarray, sp: np.ndarray, *, burn_in_h: float, rise_min_c: float, arrive_c: float,
          overshoot_window_min: int) -> list[dict]:
    """Every setpoint rise of at least ``rise_min_c`` after the burn-in (one-minute grid): arrival (air within
    ``arrive_c`` of the setpoint), end of the step, overshoot after the arrival (max of air - setpoint over
    ``overshoot_window_min`` or until the next change, floored at 0)."""
    n = len(t)
    out = []
    for i in range(1, n):
        if t[i] < burn_in_h * HOUR_S or not sp[i] >= sp[i - 1] + rise_min_c:
            continue
        j_end = i
        while j_end < n and abs(sp[j_end] - sp[i]) < 0.01:
            j_end += 1
        arr = next((k for k in range(i, j_end) if air[k] >= sp[k] - arrive_c), None)
        rec = {"i": i, "j_end": j_end, "t_h": t[i] / HOUR_S, "reached": arr is not None}
        if arr is not None:
            rec["arr"] = arr
            o = np.arange(arr, min(arr + overshoot_window_min, j_end))
            rec["overshoot"] = float(max(0.0, np.max(air[o] - sp[o]))) if len(o) else None
        out.append(rec)
    return out


def _comfort_requires(p: dict) -> list[str]:
    cut_state = p.get("cut_state", "guard_cut")
    return ["grid.t", "grid.air", "grid.setpoint", "calc.t"] + ([f"state.{cut_state}"] if cut_state else [])


@metric("comfort_grid_b", requires=_comfort_requires)
def comfort_grid_b(run: RunData, *, from_h: float, to_h: float | None = None, burn_in_h: float = 48.0,
                   rise_min_c: float = 0.95, arrive_c: float = 0.30, overshoot_window_min: int = 360,
                   steady_after_min: int = 240, late_arrive_c: float = 0.10, cut_state: str | None = "guard_cut",
                   cut_after_min: int = 180) -> dict:
    """Comfort in the window ``from_h`` - ``to_h`` (rises and cut releases counted by their start time):
    ``overshoot``: mean overshoot of the reached rises (see ``rises``); ``steady_error``: |mean(air - setpoint)| over
    the steady minutes (after the burn-in, outside rises, ``steady_after_min`` after a change); ``lateness_min``:
    median of the minutes from each rise to the air within ``late_arrive_c`` of the setpoint (the step length when
    never); ``cut_undershoot``: lowest air - setpoint over ``cut_after_min`` after the end of each period of the
    calculation state ``cut_state`` (None without one; ``cut_state: null`` for an algorithm without cuts); ``n_cuts``,
    ``n_rises``."""
    t = run.channel("grid.t")
    check_minute_grid(t)
    air, sp = run.demand_signed("grid.air"), run.demand_signed("grid.setpoint")
    n = len(t)
    end_h = run.duration_h
    burn = t >= burn_in_h * HOUR_S
    rs = rises(t, air, sp, burn_in_h=burn_in_h, rise_min_c=rise_min_c, arrive_c=arrive_c,
               overshoot_window_min=overshoot_window_min)
    in_rise = np.zeros(n, bool)
    for x in rs:
        in_rise[x["i"]:(x["arr"] if x["reached"] else n)] = True
    steady = burn & ~in_rise & (minutes_since_change(sp) >= steady_after_min)
    e = air - sp
    for x in rs:
        i, j_end = x["i"], x["j_end"]
        k = next((k for k in range(i, j_end) if air[k] >= sp[k] - late_arrive_c), None)
        x["lateness_min"] = float((k if k is not None else j_end) - i)
    cut = run.channel(f"state.{cut_state}") if cut_state else np.zeros(0, bool)
    gt = run.channel("calc.t")
    releases = []
    for k in range(1, len(cut)):
        if cut[k - 1] and not cut[k]:
            i = int(np.searchsorted(t, gt[k]))
            if i >= n:
                continue
            j = min(n, i + cut_after_min + 1)
            releases.append({"t_h": gt[k] / HOUR_S, "under": float(np.min(e[i:j]))})
    w0 = float(from_h)
    last = to_h is None or to_h >= end_h
    w1 = end_h if last else float(to_h)
    if w1 <= w0:
        return {"overshoot": None, "steady_error": None, "lateness_min": None, "cut_undershoot": None,
                "n_cuts": 0, "n_rises": 0}
    if last:
        w1 += 1e-3
    rw = [x for x in rs if w0 * HOUR_S <= x["t_h"] * HOUR_S < w1 * HOUR_S]
    ov = [x["overshoot"] for x in rw if x["reached"] and x.get("overshoot") is not None]
    late = [x["lateness_min"] for x in rw]
    m = steady & (t >= w0 * HOUR_S) & (t < w1 * HOUR_S)
    cw = [c for c in releases if w0 <= c["t_h"] < w1]
    return {"overshoot": float(np.mean(ov)) if ov else None,
            "steady_error": float(abs(np.mean(e[m]))) if m.any() else None,
            "lateness_min": float(np.median(late)) if late else None,
            "cut_undershoot": min(c["under"] for c in cw) if cw else None,
            "n_cuts": len(cw), "n_rises": len(rw)}


# -- b windows ---------------------------------------------------------------------------------------------------------
@metric("b_episode_counters", requires=["record.probes.estimator_state.end"])
def b_episode_counters(run: RunData) -> dict:
    """Passive (b) episodes of an estimator that logs them (``b_episodes``: [episode key, accepted windows seen,
    windows dropped]): number of episodes, windows seen and dropped, share of the windows dropped (overall and mean of
    the per-episode shares), windows seen per episode, share of the episodes with at least one drop, windows held at
    the end. An estimator without an episode log gives 0 episodes and None shares."""
    end = run.channel("record.probes.estimator_state.end")
    eps = end.get("b_episodes") or []
    seen = sum(e[1] for e in eps)
    dropped = sum(e[2] for e in eps)
    shares = [e[2] / e[1] for e in eps if e[1] > 0]
    return {"count": len(eps), "seen": seen, "dropped": dropped,
            "dropped_share_overall": dropped / seen if seen else None,
            "dropped_share_mean": float(np.mean(shares)) if shares else None,
            "seen_per_episode": seen / len(eps) if eps else None,
            "cut_share": float(np.mean([s > 0 for s in shares])) if shares else None,
            "held_end": end.get("b_held")}


# -- pulses and calibration (probes recorded by the benches that need them) --------------------------------------------
PULSE_KINDS = ("all", "learning", "calibration")
PULSE_CALIBRATION_COLUMN = 4    # probe ``pulses`` rows: [start s, end s, heat start s, heat end s, calibration, ...]
PULSE_HEAT_START_COLUMN = 2


@metric("pulse_comfort", requires=["record.probes.pulses", "grid.t", "grid.air", "grid.setpoint"])
def pulse_comfort(run: RunData, *, from_h: float = 0.0, to_h: float | None = None, after_min: float = 60.0,
                  above_c: float = 0.3, kind: str = "all") -> dict:
    """Measurement pulses started in the window (probe ``pulses``: rows [start s, end s, ...]; ``kind``: all, the
    pulses of the learning stage, or those of a calibration (column 4)): count, pulses that reached their heating step
    (``heated``), depth above the setpoint (max of air - setpoint from the start of a pulse to ``after_min`` after its
    end; the worst pulse and the mean), depth below the setpoint (max of setpoint - air, same span), minutes with the
    air more than ``above_c`` above the setpoint over those spans. Temperatures signed by the demand."""
    if kind not in PULSE_KINDS:
        raise ValueError(f"pulse_comfort kind: one of {list(PULSE_KINDS)}")
    t = run.channel("grid.t")
    air, sp = run.demand_signed("grid.air"), run.demand_signed("grid.setpoint")
    w0, w1 = float(from_h) * HOUR_S, _end_h(run, to_h) * HOUR_S
    pulses = [p for p in run.channel("record.probes.pulses") if w0 <= float(p[0]) < w1]
    if kind != "all":
        want = 1.0 if kind == "calibration" else 0.0
        pulses = [p for p in pulses if len(p) > PULSE_CALIBRATION_COLUMN and float(p[PULSE_CALIBRATION_COLUMN]) == want]
    heated = sum(1 for p in pulses if len(p) > PULSE_HEAT_START_COLUMN and p[PULSE_HEAT_START_COLUMN] == p[PULSE_HEAT_START_COLUMN])
    above, below, minutes_above = [], [], 0
    for start, end in ((float(p[0]), float(p[1])) for p in pulses):
        m = (t >= start) & (t <= end + after_min * MINUTE_S)
        if not m.any():
            continue
        e = air[m] - sp[m]
        above.append(float(max(0.0, np.max(e))))
        below.append(float(max(0.0, np.max(-e))))
        minutes_above += int(np.count_nonzero(e > above_c))
    return {"count": len(pulses), "heated": heated, "max_above_c": max(above) if above else None,
            "mean_above_c": float(np.mean(above)) if above else None, "max_below_c": max(below) if below else None,
            "mean_below_c": float(np.mean(below)) if below else None, "minutes_above": minutes_above}


@metric("calibration_outcome", requires=["record.probes.calibration"])
def calibration_outcome(run: RunData) -> dict:
    """Outcome of a calibration request (probe ``calibration``: requested_s, started_s and finished_s or None, outcome
    text, pulses, applied: names of what the calibration applied): hours from the request to the start and to the end
    (None when it did not start or is unfinished), outcome, pulses, and one flag per applied value
    (``applied_<name>``: a, b, emitter_lag; 1 or 0)."""
    cal = run.channel("record.probes.calibration")
    out: dict[str, Any] = {f"applied_{name}": 0.0 for name in CALIBRATION_APPLIED}
    if cal is None:
        return {"requested_h": None, "start_delay_h": None, "duration_h": None, "outcome": None, "pulses": 0, **out}
    requested, started, finished = cal.get("requested_s"), cal.get("started_s"), cal.get("finished_s")
    out.update({"requested_h": None if requested is None else float(requested) / HOUR_S,
                "start_delay_h": None if requested is None or started is None
                else (float(started) - float(requested)) / HOUR_S,
                "duration_h": None if requested is None or finished is None
                else (float(finished) - float(requested)) / HOUR_S,
                "outcome": cal.get("outcome"), "pulses": int(cal.get("pulses", 0))})
    for name in cal.get("applied", []):
        out[f"applied_{name}"] = 1.0
    return out


CALIBRATION_APPLIED = ("a", "b", "emitter_lag")


@metric("kept_values_accuracy", requires=["record.algorithm.start", "record.algorithm.values_kept_h",
                                          "record.truth_timeline"])
def kept_values_accuracy(run: RunData) -> dict:
    """Values kept by the readings of the start (SmartPI's published ``learning.start``: heating rate, loss
    coefficient, emitter lag) against the plant truth in force when they were kept: ``kept`` (1 or 0), hours to the
    keep (``kept_h``), relative errors (``a_rel``, ``b_rel``, ``lag_rel``) and their absolute values; None when nothing
    is kept (or no b kept)."""
    start = run.channel("record.algorithm.start")
    kept_h = run.channel("record.algorithm.values_kept_h")
    out: dict[str, Any] = {"kept": 0.0, "kept_h": kept_h}
    for name in ("a", "b", "lag"):
        out.update({f"{name}_rel": None, f"{name}_abs_rel": None})
    if not start or not start.get("values_kept") or kept_h is None:
        return out
    timeline = run.channel("record.truth_timeline")
    row = [r for r in timeline if float(r[0]) <= float(kept_h) * HOUR_S + 1e-9][-1]
    out["kept"] = 1.0
    for name, key, truth in (("a", "kept_a", float(row[1])), ("b", "kept_b", float(row[2])),
                             ("lag", "kept_lag_s", float(row[3]))):
        value = start.get(key)
        if value is not None:
            rel = float(value) / truth - 1.0
            out.update({f"{name}_rel": rel, f"{name}_abs_rel": abs(rel)})
    return out
