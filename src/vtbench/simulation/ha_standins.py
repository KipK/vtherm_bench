"""Home Assistant stand-ins: what a plugin handler reaches through ``hass`` in a simulated run.

There is no event loop and no executor in the simulation. The stand-ins keep the order of Home Assistant and make
every wait instantaneous:

- ``hass.async_create_task`` / ``async_create_background_task``: the coroutine is queued and runs to its end once the
  simulated event that created it has been handled (``drain_tasks``), at the same simulated time. A task is therefore
  not ``done()`` while the code that created it still runs, as in Home Assistant.
- ``hass.async_add_executor_job``: the job runs at once, in the calling thread; its result is ready when awaited. The
  computing time of a job is not simulated: its result is in place before the next simulated event.
- ``async_track_time_interval`` / ``async_call_later``: events of the simulation queue (``RUNTIME_TIMER``); an
  interval timer fires every interval from its creation; a coroutine action starts at once (Home Assistant starts
  it eagerly) and runs to its end.
- ``Store``: an in-memory store per key. A write keeps the JSON round trip of Home Assistant's file store (what a later
  load returns is what a restart would read); ``async_delay_save`` keeps Home Assistant's debounce (each call pushes
  the write back to its own deadline; the data function is called when the write happens). Delayed writes are
  ``SOFTWARE_TIMER`` events: they do not advance the plant. In a run without a restart event nothing loads a store
  back after a write: the writes keep their timing and count but are not materialised (no data function call, no JSON
  round trip); a load of a key written that way fails loudly.
- ``hass.states.get``: states set by the simulation (timed events), None for any other entity.
- ``hass.bus.async_fire``, persistent notifications and repair issues: recorded with the simulated time.
- ``hass.services.async_call``: recorded with the simulated time; no service runs (the only services the products
  call are notifications).
- ``hass.config``: home position, time zone, language, unit system in Celsius (``units.temperature_unit``) and a
  configuration folder that does not exist (``path()``: the products only test there for files of old versions).
- ``hass.config_entries.async_update_entry``: the entry's data or options replaced in memory and the change recorded
  (time, entry, changed keys and their values); no update listener runs (no reload).
- translations: none (the product code falls back to its own texts).
- entity registry (``entity_registry.async_get``): empty, the simulation sets up no entity platform (the plugin's
  diagnostic sensor does not exist): ``async_get_entity_id`` answers None; any other registry call fails.
- ``homeassistant.util.dt.now`` / ``utcnow``: the simulated wall clock.

Any other Home Assistant service is absent: a call to it fails loudly instead of being invented.
"""

from __future__ import annotations

import datetime as _dt
import logging
import sys
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable
from unittest.mock import patch

from .clock import run_coroutine
from .event_queue import Priority

if TYPE_CHECKING:  # pragma: no cover
    from .run import Simulation

_LOGGER = logging.getLogger(__name__)

RUNTIME_TIMER = "runtime_timer"        # timer of the runtime: advances the plant like any event
SOFTWARE_TIMER = "software_timer"      # deferred software action (store write): the plant is not advanced


# -- awaitables and tasks ------------------------------------------------------------------------------------------
class CompletedJob:
    """Result of an executor job that already ran: awaiting it never suspends."""

    def __init__(self, result: Any = None, error: BaseException | None = None) -> None:
        self._result, self._error = result, error

    def __await__(self):
        if self._error is not None:
            raise self._error
        return self._result
        yield  # pragma: no cover  (makes this a generator)

    def done(self) -> bool:
        return True

    def result(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._result


class SimTask:
    """A coroutine queued by ``async_create_task``; it runs when the current simulated event is handled."""

    def __init__(self, coro, name: str | None) -> None:
        self.coro, self.name = coro, name
        self._done = False
        self._cancelled = False
        self._result: Any = None

    def done(self) -> bool:
        return self._done

    def cancelled(self) -> bool:
        return self._cancelled

    def cancel(self, msg: Any = None) -> bool:
        if self._done:
            return False
        self.coro.close()
        self._done = self._cancelled = True
        return True

    def result(self) -> Any:
        return self._result


# -- configuration, states, bus, config entries --------------------------------------------------------------------
@dataclass(frozen=True)
class SimUnits:
    """``hass.config.units``: the metric system (temperatures in Celsius)."""

    temperature_unit: str = "°C"


# Configuration folder of the simulated Home Assistant: an absolute path that never exists.
SIM_CONFIG_DIR = "/nonexistent/vtbench-home-assistant-config"


@dataclass
class SimConfig:
    """``hass.config``: home position, time zone, language, units, configuration folder."""

    latitude: float | None = None
    longitude: float | None = None
    time_zone: str = "UTC"
    language: str = "en"
    components: set = field(default_factory=set)
    units: SimUnits = field(default_factory=SimUnits)
    config_dir: str = SIM_CONFIG_DIR

    def path(self, *parts: str) -> str:
        import os

        return os.path.join(self.config_dir, *parts)


@dataclass
class SimState:
    entity_id: str
    state: str
    attributes: dict = field(default_factory=dict)
    last_changed: _dt.datetime | None = None
    last_updated: _dt.datetime | None = None
    last_reported: _dt.datetime | None = None


class SimStates:
    def __init__(self, hass: "SimHass") -> None:
        self._hass = hass
        self._states: dict[str, SimState] = {}

    def get(self, entity_id: str) -> SimState | None:
        return self._states.get(entity_id)

    def set(self, entity_id: str, state: str, attributes: dict | None = None) -> None:
        now = self._hass.utcnow()
        old = self._states.get(entity_id)
        changed = old is None or old.state != str(state)
        self._states[entity_id] = SimState(entity_id, str(state), dict(attributes or {}),
                                           now if changed else old.last_changed, now, now)


class SimBus:
    def __init__(self, hass: "SimHass") -> None:
        self._hass = hass
        self.events: list[list] = []

    def async_fire(self, event_type: str, event_data: dict | None = None, *args, **kwargs) -> None:
        self.events.append([self._hass.sim_time(), str(event_type), dict(event_data or {})])


@dataclass
class SimConfigEntry:
    domain: str
    data: dict
    options: dict = field(default_factory=dict)
    unique_id: str | None = None
    entry_id: str = ""
    title: str = ""
    disabled_by: Any = None


class SimServices:
    """``hass.services``: calls recorded, nothing run."""

    def __init__(self, hass: "SimHass") -> None:
        self._hass = hass
        self.calls: list[list] = []          # [t, domain, service, data]

    async def async_call(self, domain: str, service: str, service_data: dict | None = None, blocking: bool = False,
                         *args, **kwargs) -> None:
        self.calls.append([self._hass.sim_time(), str(domain), str(service), dict(service_data or {})])


class SimConfigEntries:
    def __init__(self, hass: "SimHass | None" = None) -> None:
        self._hass = hass
        self._entries: list[SimConfigEntry] = []
        self.updates: list[list] = []        # [t, entry id, part ("data" | "options"), {changed key: new value}]

    def add(self, entry: SimConfigEntry) -> None:
        if not entry.entry_id:
            entry.entry_id = f"entry_{len(self._entries) + 1}"
        self._entries.append(entry)

    def async_entries(self, domain: str | None = None, include_ignore: bool = True,
                      include_disabled: bool = True) -> list[SimConfigEntry]:
        return [e for e in self._entries if (domain is None or e.domain == domain)
                and (include_disabled or e.disabled_by is None)]

    def async_get_entry(self, entry_id: str) -> SimConfigEntry | None:
        return next((e for e in self._entries if e.entry_id == entry_id), None)

    def async_update_entry(self, entry: SimConfigEntry, *, data: dict | None = None, options: dict | None = None,
                           title: str | None = None, **kwargs) -> bool:
        """Replace the entry's data and options (no update listener, no reload); return whether anything changed."""
        if kwargs:
            raise NotImplementedError(f"config entry update of {sorted(kwargs)} is not simulated")
        changed = False
        t = self._hass.sim_time() if self._hass is not None else 0.0
        for part, new in (("data", data), ("options", options)):
            if new is None:
                continue
            old = getattr(entry, part)
            diff = {k: v for k, v in new.items() if k not in old or old[k] != v}
            removed = sorted(set(old) - set(new))
            if diff or removed:
                changed = True
                self.updates.append([t, entry.entry_id, part, {**diff, **{k: None for k in removed}}])
                setattr(entry, part, dict(new))
        if title is not None and title != entry.title:
            entry.title = title
            changed = True
        return changed


# -- hass ----------------------------------------------------------------------------------------------------------
class SimHass:
    """The ``hass`` object given to the plugin: configuration, states, bus, config entries, tasks, executor."""

    def __init__(self, sim: "Simulation", config: SimConfig, *, materialise_store_writes: bool = True) -> None:
        self.sim = sim
        self.config = config
        self.materialise_store_writes = materialise_store_writes
        self.data: dict = {}
        self.states = SimStates(self)
        self.bus = SimBus(self)
        self.services = SimServices(self)
        self.config_entries = SimConfigEntries(self)
        self.storage: dict[str, Any] = {}          # Store key -> data as a restart would read it
        self.notifications: list[list] = []         # [t, action, notification id, title]
        self.issues: list[list] = []                # [t, action, domain, issue id]
        self.task_errors: list[list] = []           # [t, task name, error]
        self._tasks: list[SimTask] = []
        self.counters = {"tasks": 0, "executor_jobs": 0, "store_writes": 0}

    # -- clock -----------------------------------------------------------------------------------------------------
    def sim_time(self) -> float:
        return float(self.sim.clock.t)

    def utcnow(self) -> _dt.datetime:
        return self.sim.clock.wall_datetime(self.sim.clock.t)

    def local_now(self, time_zone: _dt.tzinfo | None = None) -> _dt.datetime:
        from zoneinfo import ZoneInfo

        return self.utcnow().astimezone(time_zone or ZoneInfo(self.config.time_zone))

    # -- loop ------------------------------------------------------------------------------------------------------
    def verify_event_loop_thread(self, what: str) -> None:
        """Everything runs in the simulation thread."""

    def async_create_task(self, target, name: str | None = None, eager_start: bool = True) -> SimTask:
        task = SimTask(target, name)
        self._tasks.append(task)
        self.counters["tasks"] += 1
        return task

    def async_create_background_task(self, target, name: str, eager_start: bool = True) -> SimTask:
        return self.async_create_task(target, name)

    def async_add_executor_job(self, target: Callable, *args) -> CompletedJob:
        self.counters["executor_jobs"] += 1
        try:
            return CompletedJob(target(*args))
        except Exception as err:  # noqa: BLE001  (given to the awaiting code, as an executor future would)
            return CompletedJob(error=err)

    def drain_tasks(self) -> None:
        """Run the queued tasks (and the tasks they queue) to their end."""
        while self._tasks:
            tasks, self._tasks = self._tasks, []
            for task in tasks:
                if task.done():
                    continue
                try:
                    task._result = run_coroutine(task.coro)
                except Exception as err:  # noqa: BLE001  Home Assistant logs a failed task and goes on
                    _LOGGER.error("task %s failed: %r", task.name, err)
                    self.task_errors.append([self.sim_time(), str(task.name), repr(err)])
                task._done = True

    # -- timers ----------------------------------------------------------------------------------------------------
    def call_at(self, t: float, action: Callable[[], None], *, priority: float, advances_plant: bool = True):
        """Queue ``action()`` at simulated time ``t``; return the cancel function."""
        handle = _TimerHandle(action)
        self.sim.queue.push(t, priority, RUNTIME_TIMER if advances_plant else SOFTWARE_TIMER, handle)
        return handle.cancel

    def summary(self) -> dict:
        return {"counters": dict(self.counters), "bus_events": len(self.bus.events),
                "notifications": self.notifications, "issues": self.issues, "task_errors": self.task_errors,
                "storage_keys": sorted(self.storage)}


class _TimerHandle:
    def __init__(self, action: Callable[[], None]) -> None:
        self.action: Callable[[], None] | None = action

    def cancel(self) -> None:
        self.action = None

    def fire(self) -> None:
        if self.action is not None:
            action, self.action = self.action, None
            action()


def _run_action(hass: SimHass, action, now: _dt.datetime) -> None:
    """Run a timer action as Home Assistant does: a coroutine function becomes an eagerly started task, which runs
    to its end here since nothing suspends in the simulation."""
    out = action(now)
    if hasattr(out, "send"):
        run_coroutine(out)


def track_time_interval(hass: SimHass, action, interval: _dt.timedelta, *, name: str | None = None,
                        cancel_on_shutdown: bool | None = None):
    """Stand-in of ``homeassistant.helpers.event.async_track_time_interval``."""
    seconds = interval.total_seconds()
    state = {"cancel": None, "active": True}

    def schedule(t: float) -> None:
        state["cancel"] = hass.call_at(t + seconds, fire, priority=Priority.ALGORITHM_TIMER)

    def fire() -> None:
        if not state["active"]:
            return
        t = hass.sim_time()
        schedule(t)                       # Home Assistant schedules the next run before running the action
        _run_action(hass, action, hass.utcnow())

    def remove() -> None:
        state["active"] = False
        if state["cancel"] is not None:
            state["cancel"]()

    schedule(hass.sim_time())
    return remove


def call_later(hass: SimHass, delay, action):
    """Stand-in of ``homeassistant.helpers.event.async_call_later``."""
    seconds = delay.total_seconds() if isinstance(delay, _dt.timedelta) else float(delay)
    return hass.call_at(hass.sim_time() + seconds, lambda: _run_action(hass, action, hass.utcnow()),
                        priority=Priority.ALGORITHM_TIMER)


# -- store ---------------------------------------------------------------------------------------------------------
NOT_MATERIALISED = "vtbench: store write counted, not materialised"


class SimStore:
    """Stand-in of ``homeassistant.helpers.storage.Store``, in memory, keyed by the store key."""

    def __init__(self, hass: SimHass, version: int, key: str, *args, **kwargs) -> None:
        self.hass, self.version, self.key = hass, version, key
        self._data_func: Callable[[], Any] | None = None
        self._cancel_write: Callable[[], None] | None = None
        self._write_due: float | None = None
        self._next_write_time: float | None = None

    @staticmethod
    def _round_trip(data: Any) -> Any:
        from homeassistant.helpers import json as json_helper
        from homeassistant.util.json import json_loads

        _mode, payload = json_helper.prepare_save_json(data)
        return json_loads(payload)

    async def async_load(self) -> Any:
        stored = self.hass.storage.get(self.key)
        if stored is NOT_MATERIALISED:
            raise RuntimeError(f"store {self.key}: loaded after a write that was not materialised (a run that reads "
                               f"a store back must materialise its writes)")
        return None if stored is None else self._round_trip(stored)

    def _write(self, data: Any) -> None:
        self.hass.storage[self.key] = self._round_trip(data)
        self.hass.counters["store_writes"] += 1

    def _write_counted(self) -> None:
        self.hass.storage[self.key] = NOT_MATERIALISED
        self.hass.counters["store_writes"] += 1

    def _cancel_delayed(self) -> None:
        if self._cancel_write is not None:
            self._cancel_write()
        self._cancel_write = self._write_due = self._next_write_time = None
        self._data_func = None

    async def async_save(self, data: Any) -> None:
        self._cancel_delayed()
        if self.hass.materialise_store_writes:
            self._write(data)
        else:
            self._write_counted()

    def async_delay_save(self, data_func: Callable[[], Any], delay: float = 0) -> None:
        self._data_func = data_func
        when = self.hass.sim_time() + float(delay)
        if self._write_due is not None and self._write_due < when:
            self._next_write_time = when
            return
        self._schedule(when)

    def _schedule(self, when: float) -> None:
        if self._cancel_write is not None:
            self._cancel_write()
        self._write_due = when
        self._cancel_write = self.hass.call_at(when, self._delayed_write, priority=Priority.SOFTWARE,
                                               advances_plant=False)

    def _delayed_write(self) -> None:
        if self._next_write_time is not None and self.hass.sim_time() < self._next_write_time:
            when, self._next_write_time = self._next_write_time, None
            self._schedule(when)
            return
        func = self._data_func
        self._cancel_write = self._write_due = self._next_write_time = None
        self._data_func = None
        if func is not None:
            if self.hass.materialise_store_writes:
                self._write(func())
            else:
                self._write_counted()

    async def async_remove(self) -> None:
        self._cancel_delayed()
        self.hass.storage.pop(self.key, None)


# -- notifications, issues, translations ---------------------------------------------------------------------------
def _notification_create(hass, message, title=None, notification_id=None, *args, **kwargs) -> None:
    hass.notifications.append([hass.sim_time(), "create", notification_id, title])


def _notification_dismiss(hass, notification_id, *args, **kwargs) -> None:
    hass.notifications.append([hass.sim_time(), "dismiss", notification_id, None])


def _issue_create(hass, domain, issue_id, *args, **kwargs) -> None:
    hass.issues.append([hass.sim_time(), "create", domain, issue_id])


def _issue_delete(hass, domain, issue_id, *args, **kwargs) -> None:
    hass.issues.append([hass.sim_time(), "delete", domain, issue_id])


async def _no_translations(hass, language, category, integrations=None, config_flow=None) -> dict:
    return {}


class SimEntityRegistry:
    """The entity registry of a simulated run: no entity platform is set up, so no entity is registered."""

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str) -> None:
        return None


_ENTITY_REGISTRY = SimEntityRegistry()


def _entity_registry(hass) -> SimEntityRegistry:
    return _ENTITY_REGISTRY


# -- patching ------------------------------------------------------------------------------------------------------
def home_assistant_patches(hass: SimHass, module_prefixes: tuple[str, ...]) -> ExitStack:
    """Replace the Home Assistant functions above for the duration of the run (returned stack: close to undo).

    The Home Assistant modules are patched, and so are the names that already-imported modules of
    ``module_prefixes`` bound with ``from ... import``.
    """
    from homeassistant.components import persistent_notification
    from homeassistant.helpers import entity_registry, event, issue_registry, storage, translation
    from homeassistant.util import dt as dt_util

    replacements = [
        (event, "async_track_time_interval", track_time_interval),
        (event, "async_call_later", call_later),
        (storage, "Store", SimStore),
        (persistent_notification, "async_create", _notification_create),
        (persistent_notification, "async_dismiss", _notification_dismiss),
        (issue_registry, "async_create_issue", _issue_create),
        (issue_registry, "async_delete_issue", _issue_delete),
        (translation, "async_get_translations", _no_translations),
        (entity_registry, "async_get", _entity_registry),
        (dt_util, "utcnow", lambda: hass.utcnow()),
        (dt_util, "now", lambda time_zone=None: hass.local_now(time_zone)),
    ]
    stack = ExitStack()
    originals = {}
    for module, name, new in replacements:
        originals[id(getattr(module, name))] = new
        stack.enter_context(patch.object(module, name, new))
    for mod_name, module in list(sys.modules.items()):
        if module is None or not mod_name.startswith(module_prefixes):
            continue
        for attr, value in list(vars(module).items()):
            new = originals.get(id(value))
            if new is not None:
                stack.enter_context(patch.object(module, attr, new))
    return stack
