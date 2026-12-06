"""The Versatile Thermostat runtime seen by a plugin handler (``vtherm_api`` thermostat runtime contract).

``ThermostatRuntime`` implements ``InterfaceThermostatRuntime`` and ``InterfaceTemperatureTimestampRuntime`` over the
VT replica of the engine (``VtThermostat``: measurements, setpoint, mode, slope) and its cycle scheduler replica,
which ``CycleSchedulerApi`` exposes through the ``InterfaceCycleScheduler`` contract (async calls, receipt callbacks
with a remover). It follows Versatile Thermostat (``thermostat_prop.py``, ``base_thermostat.py``) for a switch
thermostat, and ``thermostat_valve.py`` for a thermostat over a valve (its ``valve_open_percent``, its valve
regulation settings ``_auto_regulation_dpercent`` and ``_auto_regulation_period_min``, its underlying valve with the
default opening settings, the attributes a plugin reads):

- ``on_percent``: the algorithm's on percent, clamped by ``max_on_percent`` (none here); no safety mode;
- ``async_control_heating(timestamp, force)``: the slope is aged (VT's window manager, ``manage_window_auto(in_cycle=
  True)``: a fake point when the last measurement is 30 min old or more), the handler's ``control_heating``, then
  ``should_publish_intermediate`` (the published attributes themselves are not simulated);
- ``async_underlying_entity_turn_off``: the running cycle is cancelled, then the switch is turned off;
- the window, safety and power managers are inert (no detection), the HVAC off reason is None;
- ``now`` and the measurement timestamps come from the simulated clock (aware datetimes in the Home Assistant zone).
"""

from __future__ import annotations

import datetime as _dt
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo

from ..clock import run_coroutine

if TYPE_CHECKING:  # pragma: no cover
    from ..ha_standins import SimHass
    from .cycle_scheduler import CycleScheduler
    from .thermostat import VtThermostat


class _InertManager:
    """A VT feature manager that never detects anything (window, safety, power)."""

    is_window_detected = False
    is_safety_detected = False
    is_overpowering_detected = False
    is_detected = False
    is_configured = False


class CycleSchedulerApi:
    """``InterfaceCycleScheduler`` over the cycle scheduler replica."""

    def __init__(self, scheduler: "CycleScheduler") -> None:
        self._s = scheduler

    @property
    def is_cycle_running(self) -> bool:
        return self._s.running

    @property
    def is_valve_mode(self) -> bool:
        return self._s.is_valve_mode

    @property
    def min_activation_delay(self) -> int:
        return self._s.min_activation_delay

    @min_activation_delay.setter
    def min_activation_delay(self, value: int) -> None:
        self._s.min_activation_delay = value

    @property
    def min_deactivation_delay(self) -> int:
        return self._s.min_deactivation_delay

    @min_deactivation_delay.setter
    def min_deactivation_delay(self, value: int) -> None:
        self._s.min_deactivation_delay = value

    def register_cycle_start_callback(self, callback: Callable[..., Any]) -> None:
        self._s.register_cycle_start_callback(callback)

    def register_cycle_end_callback(self, callback: Callable[..., Any]) -> None:
        self._s.register_cycle_end_callback(callback)

    def register_command_receipt_callback(self, callback: Callable[..., Any]) -> Callable[[], None]:
        self._s.register_command_receipt_callback(callback)
        callbacks = self._s.receipt_callbacks

        def remove() -> None:
            if callback in callbacks:
                callbacks.remove(callback)

        return remove

    async def start_cycle(self, hvac_mode: Any, on_percent: float, force: bool = False) -> None:
        self._s.start_cycle(hvac_mode, on_percent, force)

    async def cancel_cycle(self) -> None:
        self._s.cancel()


class ThermostatRuntime:
    """One VT switch thermostat driving a plugin handler."""

    def __init__(self, thermostat: "VtThermostat", scheduler: "CycleScheduler", hass: "SimHass", *, name: str,
                 unique_id: str, entry_infos: dict, cycle_min: float, hvac_modes: tuple) -> None:
        self._th = thermostat
        self._scheduler = scheduler
        self._scheduler_api = CycleSchedulerApi(scheduler)
        self._hass = hass
        self._name = name
        self._unique_id = unique_id
        self._entry_infos = dict(entry_infos)
        self._cycle_min = int(cycle_min) if float(cycle_min).is_integer() else float(cycle_min)
        self._hvac_modes = tuple(hvac_modes)
        self._tz = ZoneInfo(hass.config.time_zone)
        self.handler = None
        self.prop_algorithm = None
        self.minimal_activation_delay = 0
        self.minimal_deactivation_delay = 0
        self.max_on_percent = None
        self.window_manager = _InertManager()
        self.safety_manager = _InertManager()
        self.power_manager = _InertManager()
        self.events: list[list] = []          # VT events sent by the plugin (send_event)
        self.state_writes = 0
        # VT's entity attributes: the plugin writes its own keys into ``specific_states`` (update_attributes); the
        # attributes are not published in the simulation.
        self._attr_extra_state_attributes: dict[str, Any] = {"specific_states": {}}
        valve = thermostat.valve
        if valve is not None:
            # ThermostatOverValve attributes read by plugins (valve settings check of SmartPI)
            self._auto_regulation_dpercent = valve.dpercent
            self._auto_regulation_period_min = valve.period_min
            self._underlyings = [valve.underlying]

    def __str__(self) -> str:
        return f"VersatileThermostat-{self._name}"

    # -- identity and configuration --------------------------------------------------------------------------------
    @property
    def hass(self) -> "SimHass":
        return self._hass

    @property
    def entity_id(self) -> str:
        return f"climate.{self._unique_id}"

    @property
    def name(self) -> str:
        return self._name

    @property
    def unique_id(self) -> str:
        return self._unique_id

    @property
    def entry_infos(self) -> dict:
        return self._entry_infos

    @property
    def has_prop(self) -> bool:
        return True

    @property
    def has_valve_regulation(self) -> bool:
        return False

    @property
    def cycle_min(self):
        return self._cycle_min

    @property
    def cycle_scheduler(self) -> CycleSchedulerApi:
        return self._scheduler_api

    @property
    def now(self) -> _dt.datetime:
        return self._hass.utcnow().astimezone(self._tz)

    def _local(self, t: float | None) -> _dt.datetime | None:
        return None if t is None else self._hass.sim.clock.wall_datetime(t).astimezone(self._tz)

    # -- measurements and setpoint ---------------------------------------------------------------------------------
    @property
    def current_temperature(self) -> float | None:
        return self._th.pub_value

    @property
    def current_outdoor_temperature(self) -> float | None:
        return self._th.ext_value

    @property
    def last_temperature_measure(self) -> _dt.datetime | None:
        return self._local(self._th.pub_time)

    @property
    def last_ext_temperature_measure(self) -> _dt.datetime | None:
        return self._local(self._th.ext_time)

    @property
    def last_temperature_slope(self) -> float | None:
        return self._th.slope.last_slope

    @property
    def target_temperature(self) -> float | None:
        return self._th.target

    @property
    def regulated_target_temperature(self) -> float | None:
        return self._th.target

    # -- modes and states ------------------------------------------------------------------------------------------
    @property
    def vtherm_hvac_mode(self):
        return self._th.hvac_mode

    @property
    def requested_hvac_mode(self):
        return self._th.requested_mode

    @property
    def vtherm_hvac_modes(self):
        return self._hvac_modes

    @property
    def hvac_action(self) -> str | None:
        return None

    @property
    def hvac_off_reason(self) -> str | None:
        return None

    @property
    def is_device_active(self) -> bool:
        return self._th.device_active()

    @property
    def is_overpowering_detected(self) -> bool:
        return False

    @property
    def on_percent(self) -> float | None:
        """VT ``ThermostatProp.on_percent``: the algorithm's value clamped by ``max_on_percent``."""
        algo = self.prop_algorithm
        if algo is None:
            return 0
        val = algo.on_percent
        if val is None:
            return None
        if self.max_on_percent is not None and val > self.max_on_percent:
            val = self.max_on_percent
            if hasattr(algo, "update_realized_power"):
                algo.update_realized_power(val)
        return val

    @property
    def valve_open_percent(self) -> int:
        """``ThermostatOverValve.valve_open_percent``; a switch thermostat has none (AttributeError, as in VT)."""
        valve = self._th.valve
        if valve is None:
            raise AttributeError("a switch thermostat has no valve_open_percent")
        return valve.valve_open_percent

    @property
    def valve_diagnostics(self) -> tuple:
        if self._th.valve is not None:
            raise NotImplementedError("the valve diagnostics of a thermostat over a valve are not simulated")
        return ()

    @property
    def underlying_fan_modes(self) -> list[str] | None:
        return None

    # -- actions ---------------------------------------------------------------------------------------------------
    async def async_set_underlying_fan_mode(self, fan_mode: str) -> None:
        raise NotImplementedError("a switch thermostat has no fan mode")

    async def async_underlying_entity_turn_off(self) -> None:
        self._scheduler.cancel()
        self._th.device_turn_off()

    async def async_request_state_refresh(self) -> None:
        raise NotImplementedError("state refresh requests of a plugin are not simulated")

    async def async_control_heating(self, timestamp: _dt.datetime | None = None, force: bool = False) -> bool:
        handler = self.handler
        th = self._th
        th.slope.check_age(th.ema_value, self._hass.sim.clock.time())
        await handler.control_heating(timestamp, force)
        if hasattr(handler, "should_publish_intermediate"):
            handler.should_publish_intermediate()
        return True

    def update_custom_attributes(self) -> None:
        """Published attributes are not simulated (``_attr_extra_state_attributes`` holds what the plugin writes into
        its ``specific_states``; nothing reads it)."""

    def async_write_ha_state(self) -> None:
        self.state_writes += 1

    def get_feature_manager(self, name: str):
        return None

    def send_event(self, event_type: Any, data: dict) -> None:
        self.events.append([self._hass.sim_time(), str(event_type), dict(data)])

    # -- driving (simulation side) ---------------------------------------------------------------------------------
    def control_heating(self, force: bool = False, timestamp: _dt.datetime | None = None) -> None:
        run_coroutine(self.async_control_heating(timestamp, force))
