"""Product handler mode: the arm's own plugin handler, created by its ``vtherm_api`` factory, driven as VT drives it.

The driver builds the simulated Home Assistant (``simulation/ha_standins.py``) and the VT thermostat runtime
(``simulation/vt_replica/runtime.py``), creates the handler with the plugin factory and calls the handler contract in
the order of Versatile Thermostat for a plugin registered after the thermostat entity was created
(``ThermostatProp.async_startup``):

1. ``factory.create(runtime)``, ``handler.init_algorithm()`` (the cycle scheduler already exists);
2. ``handler.on_scheduler_ready(scheduler)``, ``await handler.async_added_to_hass()``;
3. VT's startup (engine): the indoor and outdoor values, ``update_states`` (positional recalculation,
   ``async_control_heating(force=True)``, ``await handler.on_state_changed(True)``), a recalculation;
4. ``await handler.async_startup()``.

Then, in the run: each indoor report or outdoor change makes VT's positional recalculation
(``prop_algorithm.calculate``) then ``async_control_heating(force=False)``; VT's periodic timer calls
``async_control_heating(timestamp)``; a setpoint change runs ``update_states``; the handler's own timers and tasks run
through the stand-ins. Nothing of the handler is replaced: what the adapter adds is read-only (probes).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from ..simulation.clock import WALL_ORIGIN, run_coroutine
from ..simulation.ha_standins import SimConfig, SimConfigEntry, SimHass, home_assistant_patches
from ..simulation.vt_replica.runtime import ThermostatRuntime

if TYPE_CHECKING:  # pragma: no cover
    from ..simulation.run import Simulation
    from ..simulation.spec import RunSpec

DAY_S = 86400.0


def fixed_time_zone(start_local: str) -> str:
    """The Home Assistant time zone in which the simulated wall clock reads ``start_local`` at t = 0.

    The setpoint programs use a local clock without daylight saving time: the zone is a fixed offset (``Etc/GMT±h``),
    so the offset must be a whole number of hours.
    """
    hh, mm = (int(x) for x in start_local.split(":"))
    utc_s = WALL_ORIGIN % DAY_S
    offset_s = (hh * 3600 + mm * 60 - utc_s) % DAY_S
    if offset_s > 12 * 3600:
        offset_s -= DAY_S
    if offset_s % 3600:
        raise ValueError(f"start_local {start_local}: the local offset must be a whole number of hours")
    hours = int(offset_s // 3600)
    return "Etc/GMT" if hours == 0 else f"Etc/GMT{-hours:+d}"   # Etc/GMT+2 is two hours behind UTC


class ProductHandlerDriver:
    """Engine-facing handler of the product mode (same methods as a bench replica handler)."""

    def __init__(self, sim: "Simulation", spec: "RunSpec", *, factory: Any, hvac_modes: tuple, name: str,
                 home_position: tuple[float, float] | None, entry_infos: dict, plugin_entries: list[SimConfigEntry],
                 module_prefixes: tuple[str, ...], on_algorithm: Callable[[Any], None],
                 runtime_class: type[ThermostatRuntime] = ThermostatRuntime) -> None:
        self.sim = sim
        self.spec = spec
        self.hvac_modes = hvac_modes
        self._off = hvac_modes[2]
        self._factory = factory
        self._name = name
        self._entry_infos = entry_infos
        self._module_prefixes = module_prefixes
        self._on_algorithm = on_algorithm
        self._runtime_class = runtime_class
        lat, lon = (None, None) if home_position is None else (float(home_position[0]), float(home_position[1]))
        self.hass = SimHass(sim, SimConfig(latitude=lat, longitude=lon, time_zone=fixed_time_zone(spec.start_local)),
                            materialise_store_writes=spec.materialise_store_writes)
        for entry in plugin_entries:
            self.hass.config_entries.add(entry)
        self._patches = None
        self.runtime: ThermostatRuntime | None = None
        self.handler = None
        self.thermostat = None
        self.scheduler = None

    @property
    def algo(self):
        return self.runtime.prop_algorithm

    # -- wiring ----------------------------------------------------------------------------------------------------
    def attach(self, thermostat, scheduler) -> None:
        self.thermostat, self.scheduler = thermostat, scheduler
        self._patches = home_assistant_patches(self.hass, self._module_prefixes)
        runtime = self.runtime = self._runtime_class(
            thermostat, scheduler, self.hass, name=self._name, unique_id=self._name, entry_infos=self._entry_infos,
            cycle_min=self.spec.actuator.cycle_min, hvac_modes=self.hvac_modes)
        self.sim.after_event_hooks.append(self.hass.drain_tasks)
        handler = self.handler = runtime.handler = self._factory.create(runtime)
        handler.init_algorithm()
        self._on_algorithm(runtime.prop_algorithm)
        handler.on_scheduler_ready(runtime.cycle_scheduler)
        self.after_scheduler_ready()
        run_coroutine(handler.async_added_to_hass())

    def after_scheduler_ready(self) -> None:
        """Hook of the adapter once the handler registered its scheduler callbacks (read-only observers)."""

    def finish(self) -> None:
        if self._patches is not None:
            self._patches.close()
            self._patches = None

    # -- VT calls --------------------------------------------------------------------------------------------------
    def calculate(self, *args, **kwargs):
        """VT's positional recalculation (``ThermostatProp.recalculate``)."""
        return self.runtime.prop_algorithm.calculate(*args, **kwargs)

    def control_heating(self, force: bool = False, timestamp=None) -> None:
        self.runtime.control_heating(force=force, timestamp=timestamp)
        if self.thermostat.hvac_mode != self._off:
            self.after_control_step()

    def on_state_changed(self) -> None:
        run_coroutine(self.handler.on_state_changed(True))

    def startup(self) -> None:
        run_coroutine(self.handler.async_startup())

    def on_timer(self, t: float, data) -> None:  # pragma: no cover
        raise RuntimeError("the product handler's timers are runtime timers")

    def call_service(self, service: str, data: dict) -> None:
        """A service call of a timed event (``services`` of the adapter)."""
        raise ValueError(f"the algorithm has no service '{service}'")

    def after_control_step(self) -> None:
        """Hook of the adapter after each control and each recalculation (HVAC not off)."""

    def runtime_summary(self) -> dict:
        rt = self.runtime
        return {**self.hass.summary(), "vt_events": rt.events, "state_writes": rt.state_writes,
                "time_zone": self.hass.config.time_zone}
