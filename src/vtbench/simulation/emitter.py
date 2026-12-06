"""Emitter: a pure delay on the heater command, then a chain of distinct first-order lags.

The lags are states of the plant matrix (``thermal_plant``); this module holds the delay line. The command can only
change between plant steps (at events), so a change is recorded at the start of a step; its delayed effect at
``t_change + delay`` splits the step, so the delay is exact, not rounded to a step.
"""

from __future__ import annotations

import math

from .spec import EmitterSpec


def check_emitter(spec: EmitterSpec) -> None:
    lags = list(spec.lags_s)
    if not lags or len(set(lags)) != len(lags) or min(lags) <= 0.0 or spec.delay_s < 0.0:
        raise ValueError("emitter lags must be distinct and positive, the delay non-negative")


class CommandDelayLine:
    """Command changes (time, signed W) seen at the step starts, oldest first."""

    def __init__(self, delay_s: float) -> None:
        self.delay_s = float(delay_s)
        self.changes: list[tuple[float, float]] = []

    def reset(self, command_w: float) -> None:
        """Steady history: the command was ``command_w`` forever before the start."""
        self.changes = [(-math.inf, float(command_w))]

    def scale(self, factor: float) -> None:
        """A heater power change: the commands still in the delay line deliver with the new power."""
        self.changes = [(tc, value * factor) for tc, value in self.changes]

    def note_step_start(self, t0: float, command_w: float) -> None:
        if not self.changes:
            self.changes = [(-math.inf, command_w)]
        if command_w != self.changes[-1][1]:
            self.changes.append((t0, command_w))
        delay = self.delay_s
        # Drop the changes no longer needed (keep the one active at t0 - delay).
        while len(self.changes) >= 2 and self.changes[1][0] + delay <= t0:
            self.changes.pop(0)

    def cuts(self, t0: float, t1: float) -> list[float]:
        """Times inside (t0, t1) at which the delayed command changes."""
        delay = self.delay_s
        return [tc + delay for tc, _ in self.changes[1:] if t0 < tc + delay < t1]

    def delayed_command_at(self, t: float) -> float:
        delay = self.delay_s
        return next(v for tc, v in reversed(self.changes) if tc + delay <= t)
