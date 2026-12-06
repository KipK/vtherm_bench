"""Bitwise comparison of a run of the old bench chain with a run of this tool (``vtbench diff-traces``).

Old run: its summary ``runs/<key>.json`` (the traces are read from ``traces/<key>.npz`` next to it; the harness
block is ``db`` or ``hu``). New run: the folder holding ``trace.npz`` and ``record.json``. Floats are equal when their bits are equal (NaN equals NaN).
The first difference of each part is reported: grid sample (time, channel), calculation row (time, channel), or
summary value (path).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# One-minute grid: old name -> new name.
GRID_CHANNELS = {"t": "grid_t", "air": "grid_air", "sp": "grid_setpoint", "e_j": "grid_energy_j"}
# Per-calculation channels: old name -> new name.
CALC_CHANNELS = {
    "t": "t", "air": "air", "pub": "published", "sp": "setpoint", "kp": "kp", "ki": "ki", "integral": "integral",
    "u_ff": "u_ff", "on_pct": "on_percent", "i_mode": "integral_mode", "a": "a", "b": "b", "u_cmd": "u_cmd",
    "u_p": "u_p", "in_db": "in_deadband", "in_core": "in_core_band", "hvac_off": "hvac_off",
    "i_hold": "integral_hold_source", "p_mode": "deadband_p_mode", "b_hist_n": "b_history_len",
    "b_seen": "b_windows_seen", "b_dropped": "b_windows_dropped", "b_held": "b_held", "b_ok": "b_ok_count",
}
ESTIMATOR_STATE_KEYS = {
    "b_hist_n": "b_history_len", "has_variant": "has_b_variant", "variant": "b_variant", "x": "b_variant_x",
    "seen": "b_windows_seen", "dropped": "b_windows_dropped", "held": "b_held", "episodes": "b_episodes",
}
# Summary values: old path -> new path (dotted, integers index lists).
SUMMARY_PATHS = {
    "db.final.a": "algorithm.final.a", "db.final.b": "algorithm.final.b", "db.final.integral": "algorithm.final.integral",
    "kp_final": "algorithm.final.kp", "ki_final": "algorithm.final.ki",
    "db.truth.a": "truth.a", "db.truth.b": "truth.b", "db.lag_truth_s": "truth.emitter_first_moment_s",
    "db.deadband_c": "algorithm.deadband_c", "db.n_calc": "n_calc", "db.setpoint_events": "setpoint_changes",
    "db.codes.i_mode": "codes.integral_mode", "db.codes.i_hold": "codes.integral_hold_source",
    "db.codes.p_mode": "codes.deadband_p_mode", "db.bwin": "probes.b_windows",
    "rel_a": "algorithm.rel_a", "rel_b": "algorithm.rel_b", "exit_h": "algorithm.first_stable_h",
    "a_exit_rel": "algorithm.a_first_stable_rel", "duration_h": "algorithm.last_hour_h",
    "ok_a": "algorithm.learn_ok_count_a", "ok_b": "algorithm.learn_ok_count_b",
    "deadtime_heat_s": "algorithm.deadtime_heat_s", "deadtime_cool_s": "algorithm.deadtime_cool_s",
    "a_hist_rel": "algorithm.a_history_rel", "response_lag_s": "algorithm.response_lag_s",
}


@dataclass
class DiffResult:
    lines: list[str] = field(default_factory=list)
    identical: bool = True

    def fail(self, line: str) -> None:
        self.identical = False
        self.lines.append(line)

    def ok(self, line: str) -> None:
        self.lines.append(line)


def _bits_equal(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Element-wise bit equality of two float arrays of the same dtype, NaN equal to NaN."""
    if a.dtype != b.dtype:
        raise TypeError(f"dtype {a.dtype} != {b.dtype}")
    if a.dtype.kind != "f":
        return a == b
    view = {2: np.uint16, 4: np.uint32, 8: np.uint64}[a.dtype.itemsize]
    return (a.view(view) == b.view(view)) | (np.isnan(a) & np.isnan(b))


def _get(data, path: str):
    for part in path.split("."):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def _first_json_difference(a, b, path: str = "") -> str | None:
    if isinstance(a, float) and isinstance(b, float):
        if math.isnan(a) and math.isnan(b):
            return None
        if np.float64(a).view(np.uint64) != np.float64(b).view(np.uint64):
            return f"{path}: {a!r} != {b!r}"
        return None
    if isinstance(a, dict) and isinstance(b, dict):
        if list(a) != list(b):
            return f"{path}: keys {list(a)} != {list(b)}"
        for k in a:
            d = _first_json_difference(a[k], b[k], f"{path}.{k}")
            if d:
                return d
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _first_json_difference(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if type(a) is not type(b) or a != b:
        return f"{path}: {a!r} != {b!r}"
    return None


_MISSING = object()


def _get_or_missing(data, path: str):
    try:
        return _get(data, path)
    except (KeyError, IndexError, TypeError, ValueError):
        return _MISSING


def _old_block(old_json: dict) -> tuple[str, dict]:
    """The harness block of the old summary: ``db`` or ``hu`` (the two harness variants of the old chain)."""
    for name in ("db", "hu"):
        if isinstance(old_json.get(name), dict):
            return name, old_json[name]
    raise ValueError("old summary: no harness block (db or hu)")


def diff_run(old_summary: Path, new_dir: Path, until_h: float | None = None) -> DiffResult:
    """Compare an old-chain run with a run of this tool. ``until_h``: compare the grid and the calculation rows up to
    that hour only (a prefix: the new run may be shorter, or the old harness did something past it that the tool
    does not reproduce); the end-of-run summary values are then not compared. Old per-calculation channels and
    estimator state keys the tool does not record are listed, not compared; so are summary paths absent from either
    run."""
    res = DiffResult()
    old_json = json.loads(old_summary.read_text(encoding="utf-8"))
    old_npz = np.load(old_summary.parent.parent / "traces" / f"{old_summary.stem}.npz")
    new_json = json.loads((new_dir / "record.json").read_text(encoding="utf-8"))
    new_npz = np.load(new_dir / "trace.npz")
    limit_s = None if until_h is None else float(until_h) * 3600.0

    # one-minute grid
    t_old = old_npz["t"]
    n_old = len(t_old) if limit_s is None else int(np.searchsorted(t_old, limit_s, side="right"))
    t_new = new_npz["grid_t"]
    n_new = len(t_new) if limit_s is None else int(np.searchsorted(t_new, limit_s, side="right"))
    grid_bad = False
    for old_name, new_name in GRID_CHANNELS.items():
        a, b = old_npz[old_name][:n_old], new_npz[new_name][:n_new]
        if a.shape != b.shape:
            res.fail(f"grid {old_name}: shape {a.shape} != {b.shape}")
            grid_bad = True
            continue
        eq = _bits_equal(a, b)
        if not eq.all():
            i = int(np.argmin(eq))
            res.fail(f"grid {old_name}: first difference at sample {i} (t = {t_old[i]:.1f} s): "
                     f"old {a[i]!r} new {b[i]!r} ({int((~eq).sum())} samples differ)")
            grid_bad = True
    if not grid_bad:
        span = "" if limit_s is None else f", up to {until_h:g} h"
        res.ok(f"grid: identical ({n_old} samples x {len(GRID_CHANNELS)} channels{span})")

    # per-calculation rows
    old_fields = [str(x) for x in old_npz["glog_fields"]]
    new_fields = [str(x) for x in new_npz["calc_fields"]]
    ga, gb = old_npz["glog"], new_npz["calc"]
    if limit_s is not None:
        ga = ga[ga[:, 0] <= limit_s]
        gb = gb[gb[:, new_fields.index("t")] <= limit_s]
    compared = [(j, name, new_fields.index(CALC_CHANNELS[name])) for j, name in enumerate(old_fields)
                if CALC_CHANNELS.get(name) in new_fields]
    skipped = [name for name in old_fields if CALC_CHANNELS.get(name) not in new_fields]
    n = min(len(ga), len(gb))
    first = None
    for j, old_name, k in compared:
        eq = _bits_equal(ga[:n, j], gb[:n, k])
        if not eq.all():
            i = int(np.argmin(eq))
            if first is None or i < first[0]:
                first = (i, old_name, ga[i, j], gb[i, k])
    if first is not None:
        i, name, va, vb = first
        res.fail(f"calculations: first difference at row {i} (t = {ga[i, 0]:.1f} s), channel {name}: "
                 f"old {va!r} new {vb!r}")
    if len(ga) != len(gb):
        res.fail(f"calculations: {len(ga)} rows old, {len(gb)} rows new")
    if first is None and len(ga) == len(gb):
        res.ok(f"calculations: identical ({len(ga)} rows x {len(compared)} channels)")
    if skipped:
        res.ok(f"calculations: old channels not recorded by the tool, not compared: {', '.join(skipped)}")

    # summary values (whole runs only)
    if limit_s is not None:
        res.ok("summary: not compared (prefix comparison)")
        return res
    block_name, block = _old_block(old_json)
    bad, done, absent = 0, 0, []
    for old_path, new_path in SUMMARY_PATHS.items():
        if old_path.startswith("db."):
            old_value = _get_or_missing(block, old_path[3:])
            old_path = f"{block_name}.{old_path[3:]}"
        else:
            old_value = _get_or_missing(old_json, old_path)
        new_value = _get_or_missing(new_json, new_path)
        if old_value is _MISSING or new_value is _MISSING:
            absent.append(old_path)
            continue
        done += 1
        d = _first_json_difference(old_value, new_value, old_path)
        if d:
            res.fail(f"summary {d}")
            bad += 1
    knob = block.get("knob") or {}
    new_states = (new_json.get("probes") or {}).get("estimator_state") or {}
    for name, old_state in (("build", ((knob.get("builds") or [{}])[0]).get("state")), ("end", knob.get("end"))):
        if not isinstance(old_state, dict) or name not in new_states:
            absent.append(f"estimator_state.{name}")
            continue
        for old_key, value in old_state.items():
            new_key = ESTIMATOR_STATE_KEYS.get(old_key)
            if new_key is None or new_key not in new_states[name]:
                absent.append(f"estimator_state.{name}.{old_key}")
                continue
            done += 1
            d = _first_json_difference(value, new_states[name][new_key], f"estimator_state.{name}.{old_key}")
            if d:
                res.fail(f"summary {d}")
                bad += 1
    if not bad:
        res.ok(f"summary: identical ({done} values)")
    if absent:
        res.ok(f"summary: absent from one of the runs, not compared: {', '.join(absent)}")
    return res


# Record values that differ between two executions of the same run without any effect on it.
RUN_DIFF_IGNORED = ("cpu_s", "wall_s", "freeze_id", "arm_snapshot", "imports")


def _pop_path(record: dict, path: str) -> None:
    """Remove the value at a dotted record path (``spec.algorithm_options``), if present."""
    *parents, last = path.split(".")
    node = record
    for part in parents:
        node = node.get(part) if isinstance(node, dict) else None
        if node is None:
            return
    if isinstance(node, dict):
        node.pop(last, None)


def diff_runs(a_dir: Path, b_dir: Path, ignored: tuple[str, ...] = RUN_DIFF_IGNORED,
              also_ignored: tuple[str, ...] = ()) -> DiffResult:
    """Bitwise comparison of two runs of this tool: every array of ``trace.npz`` and every record value but the
    timings and the provenance fields (``ignored``) and the dotted record paths of ``also_ignored`` (for two arms that
    must run alike: ``run``, ``arm``, ``spec.arm``, ``spec.algorithm_options``)."""
    res = DiffResult()
    with np.load(a_dir / "trace.npz") as za, np.load(b_dir / "trace.npz") as zb:
        names = sorted(set(za.files) | set(zb.files))
        for name in names:
            if name not in za.files or name not in zb.files:
                res.fail(f"array {name}: only in {'the first' if name in za.files else 'the second'} run")
                continue
            a, b = za[name], zb[name]
            if a.shape != b.shape or a.dtype != b.dtype:
                res.fail(f"array {name}: shape/dtype {a.shape} {a.dtype} != {b.shape} {b.dtype}")
                continue
            eq = _bits_equal(a, b) if a.dtype.kind == "f" else (a == b)
            if not np.all(eq):
                flat = np.argmin(eq.reshape(-1)) if eq.ndim else 0
                res.fail(f"array {name}: first difference at flat index {int(flat)} "
                         f"({int((~eq).sum())} elements differ)")
        if res.identical:
            res.ok(f"arrays: identical ({len(names)} arrays)")
    ra = json.loads((a_dir / "record.json").read_text(encoding="utf-8"))
    rb = json.loads((b_dir / "record.json").read_text(encoding="utf-8"))
    for key in (*ignored, *also_ignored):
        _pop_path(ra, key)
        _pop_path(rb, key)
    d = _first_json_difference(ra, rb, "record")
    if d:
        res.fail(f"record: {d}")
    else:
        extra = f"; also ignored: {', '.join(also_ignored)}" if also_ignored else ""
        res.ok(f"record: identical (timings and provenance ignored{extra})")
    return res
