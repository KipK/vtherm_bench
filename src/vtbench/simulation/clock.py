"""Simulated time.

The simulation time ``t`` is in seconds from the start of the run. The algorithm reads the clock through
``time.monotonic()`` and ``time.time()``, which are patched for the duration of the run; ``datetime.now()`` is not
patched (no algorithm decision may depend on it).
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import time as _time
from unittest.mock import patch

WALL_ORIGIN = 1_800_000_000.0   # wall clock (epoch seconds, UTC) at t = 0
MONO_ORIGIN = 1_000_000.0       # monotonic clock at t = 0


class SimClock:
    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return MONO_ORIGIN + self.t

    def time(self) -> float:
        return WALL_ORIGIN + self.t

    @staticmethod
    def wall_datetime(t: float) -> _dt.datetime:
        """Aware UTC datetime of the simulation time ``t``."""
        return _dt.datetime.fromtimestamp(WALL_ORIGIN + t, tz=_dt.timezone.utc)

    @contextlib.contextmanager
    def patched_time(self):
        """Route ``time.monotonic`` and ``time.time`` to this clock."""
        with patch.object(_time, "monotonic", self.monotonic), patch.object(_time, "time", self.time):
            yield self


def run_coroutine(coro):
    """Drive a coroutine that never suspends (the algorithm callbacks do no I/O); return its value."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise RuntimeError("algorithm coroutine suspended unexpectedly")
