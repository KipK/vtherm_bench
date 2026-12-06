"""Programs of a cell as functions of the simulation time: outdoor temperature, setpoint, free gains."""

from __future__ import annotations

import bisect

from .spec import DAY_S, HOUR_S, OutdoorProgram, SetpointProgram


def outdoor_function(program: OutdoorProgram):
    if program.kind == "constant":
        value = float(program.constant_c)
        return lambda t, _c=value: _c
    if program.kind == "steps":
        starts = [float(t) for t, _ in program.steps]
        values = [float(c) for _, c in program.steps]
        if not starts or starts[0] != 0.0 or any(b <= a for a, b in zip(starts, starts[1:])):
            raise ValueError("outdoor steps: the first starts at 0 h, the next ones later, in order")

        def stepped(t: float, _starts=starts, _values=values) -> float:
            """The value of the last step started at or before ``t``."""
            return _values[max(0, bisect.bisect_right(_starts, t) - 1)]

        return stepped
    raise ValueError(f"unknown outdoor program '{program.kind}'")


def no_gains(t: float) -> float:
    """Free gains on the air node (sun, occupants): none."""
    return 0.0


def _clock_h(text: str) -> float:
    hours, minutes = text.split(":")
    h, m = int(hours), int(minutes)
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError(f"bad clock time '{text}'")
    return h + m / 60.0


def daily_setpoint_program(entries: list[tuple[str, float]], start_local: str, duration_s: float) -> SetpointProgram:
    """Setpoint repeated every day: ``entries`` = [(local clock time "HH:MM", setpoint C)].

    The run starts at the local clock time ``start_local``. The initial setpoint is the one in force at the start;
    the changes are the entry times after the start (an entry at the start time first applies one day later), every
    day, before the end of the run.
    """
    start_h = _clock_h(start_local)
    offsets = []
    for at, value in entries:
        offset_h = (_clock_h(at) - start_h) % 24.0
        offsets.append((offset_h if offset_h > 0.0 else 24.0, float(value)))
    # In force at the start: the entry with the largest offset (the last one before the start, cyclically).
    initial = max(offsets)[1]
    changes = []
    for k in range(0, int(duration_s // DAY_S) + 2):
        for offset_h, value in offsets:
            t_h = offset_h + 24.0 * k
            if t_h * HOUR_S < duration_s:
                changes.append((t_h * HOUR_S, value))
    return SetpointProgram(initial_c=initial, changes=tuple(sorted(changes)))
