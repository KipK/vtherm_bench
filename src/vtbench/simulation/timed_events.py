"""Timed events of a cell, put in the queue at the start of the run.

Supported so far: the setpoint changes of the setpoint program, and queue marks (no-op events kept to reproduce the
old engine: popping one advances the plant to its time and records a trace point). Plant changes, setpoint
overrides, mode off/on, restarts and algorithm service calls come with the benches that need them.
"""

from __future__ import annotations

from .event_queue import EventQueue, Priority
from .spec import RunSpec

SETPOINT = "setpoint"
QUEUE_MARK = "queue_mark"


def schedule_program_events(queue: EventQueue, spec: RunSpec) -> None:
    for t, value in spec.setpoint.changes:
        queue.push(t, Priority.PROGRAM, SETPOINT, value)
    for t in spec.queue_marks_s:
        queue.push(t, Priority.PROGRAM, QUEUE_MARK)
