"""Home Assistant stand-ins of the product handler mode (no arm tree needed)."""

from __future__ import annotations

import datetime as dt

import pytest

from vtbench.algorithms.product_handler import fixed_time_zone
from vtbench.simulation.clock import SimClock
from vtbench.simulation.event_queue import EventQueue
from vtbench.simulation.ha_standins import (
    RUNTIME_TIMER,
    SOFTWARE_TIMER,
    SimConfig,
    SimHass,
    SimStore,
    home_assistant_patches,
    track_time_interval,
)


class _Sim:
    def __init__(self) -> None:
        self.clock = SimClock()
        self.queue = EventQueue()


def _hass() -> SimHass:
    return SimHass(_Sim(), SimConfig(latitude=47.0, longitude=-30.0, time_zone="Etc/GMT+2"))


def _run_until(hass: SimHass, t_end: float) -> list[tuple[float, str]]:
    """Pop the queue up to ``t_end`` as the simulation loop does; return (time, kind) of the fired events."""
    fired = []
    q = hass.sim.queue
    while q:
        t, _p, _s, kind, data = q.pop()
        if t > t_end:
            break
        hass.sim.clock.t = t
        assert kind in (RUNTIME_TIMER, SOFTWARE_TIMER)
        data.fire()
        hass.drain_tasks()
        fired.append((t, kind))
    return fired


def test_interval_timer_runs_coroutine_actions_and_stops_when_removed():
    hass = _hass()
    seen = []

    async def action(now):
        seen.append((hass.sim_time(), now))

    remove = track_time_interval(hass, action, dt.timedelta(seconds=60))
    _run_until(hass, 150)
    assert [t for t, _ in seen] == [60.0, 120.0]
    assert seen[0][1] == hass.sim.clock.wall_datetime(60.0)
    remove()
    _run_until(hass, 400)
    assert len(seen) == 2


def test_tasks_run_after_the_creating_event_and_executor_jobs_at_once():
    hass = _hass()
    order = []

    async def job():
        order.append("task start")
        value = await hass.async_add_executor_job(lambda x: x * 2, 21)
        order.append(("task end", value))

    task = hass.async_create_background_task(job(), "learning")
    order.append("creator goes on")
    assert not task.done()
    hass.drain_tasks()
    assert task.done() and order == ["creator goes on", "task start", ("task end", 42)]


def test_failed_task_is_recorded_not_raised():
    hass = _hass()

    async def broken():
        raise ValueError("boom")

    hass.async_create_task(broken(), "broken")
    hass.drain_tasks()
    assert hass.task_errors and "boom" in hass.task_errors[0][2]


def _run(coro):
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("suspended")


def test_store_round_trip_and_debounced_write():
    hass = _hass()
    store = SimStore(hass, 1, "demo")
    assert _run(store.async_load()) is None
    _run(store.async_save({"a": (1, 2)}))
    assert _run(store.async_load()) == {"a": [1, 2]}            # JSON round trip, as a file store
    state = {"v": 1}
    store.async_delay_save(lambda: dict(state), 300)
    hass.sim.clock.t = 100.0
    store.async_delay_save(lambda: dict(state), 300)               # pushes the write back to t = 400
    state["v"] = 2
    fired = _run_until(hass, 1000)
    assert fired == [(300.0, SOFTWARE_TIMER), (400.0, SOFTWARE_TIMER)]
    assert hass.storage["demo"] == {"v": 2} and hass.counters["store_writes"] == 2


def test_async_save_cancels_a_pending_delayed_write():
    hass = _hass()
    store = SimStore(hass, 1, "demo")
    store.async_delay_save(lambda: {"late": True}, 300)
    _run(store.async_save({"now": True}))
    _run_until(hass, 1000)
    assert hass.storage["demo"] == {"now": True}


def test_patches_route_home_assistant_names_and_are_undone():
    from homeassistant.helpers import event, storage
    from homeassistant.util import dt as dt_util

    hass = _hass()
    hass.sim.clock.t = 3600.0
    original = storage.Store
    with home_assistant_patches(hass, ("vtbench_no_module.",)):
        assert storage.Store is SimStore and event.async_track_time_interval is track_time_interval
        assert dt_util.utcnow() == hass.sim.clock.wall_datetime(3600.0)
        assert dt_util.now().utcoffset() == dt.timedelta(hours=-2)
    assert storage.Store is original


@pytest.mark.parametrize("start, zone", [("06:00", "Etc/GMT+2"), ("08:00", "Etc/GMT"), ("10:00", "Etc/GMT-2"),
                                          ("20:00", "Etc/GMT-12"), ("21:00", "Etc/GMT+11")])
def test_fixed_time_zone_matches_the_simulated_local_clock(start, zone):
    from zoneinfo import ZoneInfo

    assert fixed_time_zone(start) == zone
    local = SimClock.wall_datetime(0.0).astimezone(ZoneInfo(zone))
    assert f"{local:%H:%M}" == start


def test_fixed_time_zone_needs_whole_hours():
    with pytest.raises(ValueError):
        fixed_time_zone("06:30")
