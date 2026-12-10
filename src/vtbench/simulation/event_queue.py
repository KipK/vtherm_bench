"""Ordered simulation events.

Events are ordered by time, then by priority (lower first), then by insertion order. Events that became stale (a
cancelled timer, an edge of a cancelled cycle) stay in the queue and are dropped by their handler when popped; popping
them still advances the plant to their time, which is part of the reproduced arithmetic.
"""

from __future__ import annotations

import heapq
from typing import Any, NamedTuple


class Priority:
    """Order of simultaneous events (lower first)."""

    # Deferred software action of the runtime (a debounced store write); does not advance the plant. First at its
    # instant: a control falling at exactly the same simulated time (an artefact of the exact clock) must not re-arm
    # the debounce before the write.
    SOFTWARE = -1
    PROGRAM = 0            # setpoint changes and other programmed events of the cell
    WATER = 0.5            # boiler state machines and tick of a hot-water cell (before the sensor sample)
    SENSOR = 1             # internal sample of the indoor sensor
    VT_CYCLE_TIMER = 1.5   # VT periodic control timer (registered at entity add, before the algorithm timer)
    ALGORITHM_TIMER = 2    # periodic recalculation timer of the algorithm handler
    VALVE_LATER = 2.5      # deferred valve recalculation (valve actuator)
    SWITCH_EDGE = 3        # end of the ON part of a switch cycle
    CYCLE_END = 4          # end of a scheduler cycle


class Event(NamedTuple):
    t: float
    priority: float
    seq: int
    kind: str
    data: Any


class EventQueue:
    def __init__(self) -> None:
        self._heap: list = []
        self._seq = 0

    def push(self, t: float, priority: float, kind: str, data: Any = None) -> None:
        self._seq += 1
        heapq.heappush(self._heap, (t, priority, self._seq, kind, data))

    def pop(self) -> Event:
        return Event(*heapq.heappop(self._heap))

    def __bool__(self) -> bool:
        return bool(self._heap)

    def __len__(self) -> int:
        return len(self._heap)
