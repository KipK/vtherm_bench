"""Small signal helpers shared by the metrics (pure numpy, no run data)."""

from __future__ import annotations

import numpy as np

HOUR_S = 3600.0
MINUTE_S = 60.0


def hold_on_grid(t: np.ndarray, values: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """Zero-order hold of irregular samples on a grid (the first value before the first sample)."""
    k = np.clip(np.searchsorted(t, grid, side="right") - 1, 0, len(t) - 1)
    return values[k]


def minutes_since_change(setpoint: np.ndarray, threshold: float = 0.01) -> np.ndarray:
    """Per one-minute sample: minutes since the last setpoint change larger than ``threshold`` (0 at a change)."""
    change = np.r_[True, np.abs(np.diff(setpoint)) > threshold]
    out = np.zeros(len(setpoint))
    last = 0
    for i in range(len(setpoint)):
        if change[i]:
            last = i
        out[i] = i - last
    return out


def crossings(x: np.ndarray, hysteresis: float) -> int:
    """Sign changes of x with a hysteresis: the state flips only beyond +-hysteresis; the first state is not one."""
    state, n = 0, 0
    for v in x:
        if v > hysteresis:
            if state < 0:
                n += 1
            state = 1
        elif v < -hysteresis:
            if state > 0:
                n += 1
            state = -1
    return n


def first_time_h(t: np.ndarray, condition: np.ndarray) -> float | None:
    """Time (h) of the first sample where ``condition`` holds, None when never."""
    idx = np.flatnonzero(condition)
    return float(t[idx[0]] / HOUR_S) if len(idx) else None


def mean_or_none(values) -> float | None:
    vals = [v for v in values if v is not None]
    return float(np.mean(vals)) if vals else None


def range_or_none(values) -> float | None:
    """max - min of the values present, None with fewer than two."""
    vals = [v for v in values if v is not None]
    return float(max(vals) - min(vals)) if len(vals) >= 2 else None


def check_minute_grid(t: np.ndarray) -> None:
    if len(t) > 1 and not np.all(np.diff(t) == MINUTE_S):
        raise ValueError("the grid channels must be sampled every 60 s")
