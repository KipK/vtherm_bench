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
    """Command changes (time, signed W, delay s) seen at the step starts, oldest first.

    Each change keeps the pure delay in force when it was applied (``delay_s`` at that time): a timed plant change of
    the delay acts on the commands applied from then on, those already in the line arrive with their own delay. The
    delivered command at a time is the most recently applied one that has arrived: after a longer delay the last
    command applied before the change goes on until the first later one arrives; after a shorter delay a later
    command can arrive before earlier ones, which are then never delivered. With one delay for the whole run this is
    the plain pure delay.
    """

    def __init__(self, delay_s: float) -> None:
        self.delay_s = float(delay_s)
        self.changes: list[tuple[float, float, float]] = []

    def reset(self, command_w: float) -> None:
        """Steady history: the command was ``command_w`` forever before the start."""
        self.changes = [(-math.inf, float(command_w), self.delay_s)]

    def scale(self, factor: float) -> None:
        """A heater power change: the commands still in the delay line deliver with the new power."""
        self.changes = [(tc, value * factor, delay) for tc, value, delay in self.changes]

    def note_step_start(self, t0: float, command_w: float) -> None:
        if not self.changes:
            self.changes = [(-math.inf, command_w, self.delay_s)]
        if command_w != self.changes[-1][1]:
            self.changes.append((t0, command_w, self.delay_s))
        # Drop the changes no longer needed: those applied before the last one that has arrived by t0.
        last = max(i for i, (tc, _v, delay) in enumerate(self.changes) if tc + delay <= t0)
        if last:
            del self.changes[:last]

    def cuts(self, t0: float, t1: float) -> list[float]:
        """Times inside (t0, t1) at which the delivered command changes: the arrival of a change before every later
        change (all of them with one delay for the whole run)."""
        out = []
        later = math.inf            # earliest arrival of the changes applied after the one being scanned
        for tc, _v, delay in reversed(self.changes[1:]):
            arrival = tc + delay
            if arrival < later:
                if t0 < arrival < t1:
                    out.append(arrival)
                later = arrival
        out.reverse()
        return out

    def delayed_command_at(self, t: float) -> float:
        return next(v for tc, v, delay in reversed(self.changes) if tc + delay <= t)

    def delivers_history(self, t: float) -> bool:
        """The command delivered at ``t`` is the steady history before the start (no command applied has arrived)."""
        return next(tc for tc, _v, delay in reversed(self.changes) if tc + delay <= t) == -math.inf
