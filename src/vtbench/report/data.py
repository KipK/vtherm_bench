"""Per-run chart data of the report: recorded channels reduced to a fixed number of time buckets.

Every run of the same duration gets the same buckets, so that the runs of a cell and seed overlay on one time axis.
A bucket gives two points, at a quarter and three quarters of its width:
- ``minmax``: the lowest and the highest value of the bucket, in the order they occurred (the extremes survive the
  reduction; a step channel held from its last value when a bucket holds no sample);
- ``mean``: the time-weighted mean of the bucket, twice (step channels are held between their samples).
Values are rounded to a number of significant digits; a missing value is ``None`` (a gap in the chart).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

DEFAULT_BUCKETS = 600
HOUR_S = 3600.0


def bucket_edges(duration_s: float, grid_t: np.ndarray, buckets: int = DEFAULT_BUCKETS) -> np.ndarray:
    """``n + 1`` edges over ``[0, duration]``; at most one bucket per grid step."""
    n = max(1, min(int(buckets), len(grid_t) - 1 if len(grid_t) > 1 else 1))
    return np.linspace(0.0, float(duration_s), n + 1)


def x_hours(edges: np.ndarray) -> list[float]:
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        w = b - a
        out += [round((a + 0.25 * w) / HOUR_S, 4), round((a + 0.75 * w) / HOUR_S, 4)]
    return out


def _bounds(t: np.ndarray, edges: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index range ``[start, end)`` of the samples of each bucket (the last bucket includes its right edge)."""
    starts = np.searchsorted(t, edges[:-1], side="left")
    ends = np.searchsorted(t, edges[1:], side="left")
    ends[-1] = np.searchsorted(t, edges[-1], side="right")
    return starts, ends


def reduce_minmax(t: np.ndarray, v: np.ndarray, edges: np.ndarray, *, hold: bool = True) -> np.ndarray:
    """Two values per bucket: its extremes in time order (NaN samples ignored). An empty bucket holds the last value
    before it (``hold``) or is NaN."""
    t = np.asarray(t, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    starts, ends = _bounds(t, edges)
    out = np.full(2 * (len(edges) - 1), np.nan)
    for i, (s, e) in enumerate(zip(starts, ends)):
        seg = v[s:e]
        finite = np.isfinite(seg)
        if finite.any():
            idx = np.flatnonzero(finite)
            lo = idx[np.argmin(seg[idx])]
            hi = idx[np.argmax(seg[idx])]
            first, second = (lo, hi) if lo <= hi else (hi, lo)
            out[2 * i], out[2 * i + 1] = seg[first], seg[second]
        elif hold and s > 0:
            prev = v[:s][np.isfinite(v[:s])]
            if len(prev):
                out[2 * i] = out[2 * i + 1] = prev[-1]
    return out


def reduce_mean(t: np.ndarray, v: np.ndarray, edges: np.ndarray) -> np.ndarray:
    """Two equal values per bucket: the time-weighted mean of the step function ``v`` (each sample held until the
    next one; before the first sample: NaN). NaN samples count as gaps."""
    t = np.asarray(t, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    n = len(edges) - 1
    out = np.full(2 * n, np.nan)
    if len(t) == 0:
        return out
    # Integral of the held step function on a fine time axis: the sample times plus the edges.
    times = np.union1d(t, edges)
    idx = np.searchsorted(t, times, side="right") - 1
    held = np.where(idx >= 0, v[np.clip(idx, 0, len(v) - 1)], np.nan)
    dt = np.diff(times)
    seg_v = held[:-1]
    ok = np.isfinite(seg_v)
    area = np.concatenate([[0.0], np.cumsum(np.where(ok, seg_v * dt, 0.0))])
    cover = np.concatenate([[0.0], np.cumsum(np.where(ok, dt, 0.0))])
    pos = np.searchsorted(times, edges)
    a, c = np.diff(area[pos]), np.diff(cover[pos])
    mean = np.where(c > 0, a / np.where(c > 0, c, 1.0), np.nan)
    out[0::2] = mean
    out[1::2] = mean
    return out


def realised_power_percent(grid_t: np.ndarray, energy_j: np.ndarray, edges: np.ndarray,
                           full_power_w: float) -> np.ndarray:
    """Mean heater power of each bucket in % of full power, from the cumulated energy (two equal values)."""
    e = np.interp(edges, np.asarray(grid_t, dtype=np.float64), np.asarray(energy_j, dtype=np.float64))
    width = np.diff(edges)
    pct = np.diff(e) / np.where(width > 0, width, 1.0) / float(full_power_w) * 100.0
    return np.repeat(pct, 2)


def rounded(values: np.ndarray, digits: int) -> list:
    out: list[Any] = []
    for x in np.asarray(values, dtype=np.float64).tolist():
        if not math.isfinite(x):
            out.append(None)
        elif x == 0.0:
            out.append(0)
        else:
            y = float(f"{x:.{digits}g}")
            out.append(int(y) if y.is_integer() and abs(y) < 1e15 else y)
    return out


def _record_value(record: dict, path: str) -> Any:
    data: Any = record
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def series_values(source: str, arrays: dict, record: dict, edges: np.ndarray, reduce: str) -> np.ndarray | None:
    """Reduced values of one source, or None when the run did not record it."""
    if source == "heater.realised":
        power = _record_value(record, "spec.room.heater_power_w")
        if not power or "grid_energy_j" not in arrays:
            return None
        return realised_power_percent(arrays["grid_t"], arrays["grid_energy_j"], edges, float(power))
    kind, _, name = source.partition(".")
    if kind == "grid":
        key = f"grid_{name}"
        if key not in arrays:
            return None
        t, v = arrays["grid_t"], arrays[key]
    elif kind == "water":
        key = f"water_{name}"
        if key not in arrays or "water_t" not in arrays:
            return None
        t, v = arrays["water_t"], arrays[key]
    elif kind == "calc":
        fields = [str(x) for x in arrays["calc_fields"].tolist()] if "calc_fields" in arrays else []
        if name not in fields or "t" not in fields:
            return None
        calc = arrays["calc"]
        t, v = calc[:, fields.index("t")], calc[:, fields.index(name)]
    else:
        raise ValueError(f"unknown chart source '{source}'")
    if reduce == "mean":
        return reduce_mean(t, v, edges)
    return reduce_minmax(t, v, edges)


def run_chart_data(record: dict, arrays: dict, charts: list[dict], *, buckets: int = DEFAULT_BUCKETS) -> dict:
    """The chart data of one run: ``{duration_h, buckets, series: {source: [...]}, references: {path: value}}``
    (the time axis is rebuilt by the page from ``duration_h`` and ``buckets``)."""
    duration_s = float(_record_value(record, "spec.duration_s") or arrays["grid_t"][-1])
    edges = bucket_edges(duration_s, arrays["grid_t"], buckets)
    series: dict[str, list] = {}
    references: dict[str, Any] = {}
    for chart in charts:
        for s in chart["series"]:
            if s["source"] in series:
                continue
            values = series_values(s["source"], arrays, record, edges, s.get("reduce", "minmax"))
            if values is None:
                continue
            series[s["source"]] = rounded(values * float(s.get("scale", 1.0)), int(s.get("digits", 5)))
        for ref in chart.get("references", []):
            v = _record_value(record, ref["path"])
            references[ref["path"]] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {"duration_h": round(duration_s / HOUR_S, 6), "buckets": len(edges) - 1, "series": series,
            "references": references}
