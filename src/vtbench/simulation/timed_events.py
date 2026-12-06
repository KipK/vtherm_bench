"""Timed events of a cell, put in the queue at the start of the run.

- setpoint changes of the setpoint program;
- service calls of the algorithm (``events`` of the cell): at their time, the engine calls the service through the
  algorithm handler (``call_service``), as a Home Assistant service call on the thermostat would; the services an
  algorithm offers are named by its adapter (``services``);
- queue marks: no-op events kept to reproduce the old engine (popping one advances the plant to its time and records a
  trace point).

Events of the same instant run in the order setpoint changes, service calls, queue marks (insertion order of the same
priority), before the sensor sample of that instant. Plant changes, setpoint overrides, mode off/on and restarts come
with the benches that need them.
"""

from __future__ import annotations

from .event_queue import EventQueue, Priority
from .spec import RunSpec

SETPOINT = "setpoint"
SERVICE = "service"
QUEUE_MARK = "queue_mark"


def schedule_program_events(queue: EventQueue, spec: RunSpec) -> None:
    for t, value in spec.setpoint.changes:
        queue.push(t, Priority.PROGRAM, SETPOINT, value)
    for t, service, data in spec.events:
        queue.push(t, Priority.PROGRAM, SERVICE, (service, data))
    for t in spec.queue_marks_s:
        queue.push(t, Priority.PROGRAM, QUEUE_MARK)
