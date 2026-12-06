"""VT valve thermostat replica: the valve command of a thermostat over a valve.

Reproduces Versatile Thermostat at 5898669 (the commit of the cycle scheduler replica) for one valve with the default
opening settings (no minimal or maximal opening degree, no opening threshold, no maximal closing degree):

- ``ThermostatOverValve.recalculate(force)`` (``thermostat_valve.py``): a pending deferred recalculation is
  cancelled; when the last applied command is less than the regulation period old (and not forced), the
  recalculation is deferred by 20 s (``do_recalculate_later``); otherwise the algorithm's positional calculation
  (five arguments), then the thermostat's ``on_percent`` is applied with ``apply_valve_command_percent(force=True)``;
- ``apply_valve_command_percent`` and ``_retain_valve_open_percent`` (``valve_command.py``): the command is rounded to
  a whole percent; under the regulation dpercent it is 0; a change smaller than the dpercent keeps the current
  opening; a command less than the regulation period after the last applied one is deferred (unless forced); the
  retained opening is returned as a ratio;
- the deferred recalculation (``do_recalculate_later``, a Home Assistant ``async_call_later`` of 20 s): the
  thermostat recalculates, then the cycle scheduler applies its ``on_percent`` (``apply_valve_update``);
- ``UnderlyingValve.set_valve_open_percent`` with the default opening settings: the valve takes the thermostat's
  ``valve_open_percent`` (the opening-degree remap is the identity on whole percents, clamped to 0..100), sent only
  when it changes. The valve opening is the share of the heater power that reaches the emitter.

Sleep mode and the HVAC off mode of the valve are not simulated (the cells run in HEAT or COOL).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from ..event_queue import Priority

if TYPE_CHECKING:  # pragma: no cover
    from ..run import Simulation

VALVE_RECALCULATE_LATER_S = 20.0     # thermostat_valve.py do_recalculate_later: async_call_later(delay=20)
VALVE_LATER = "valve_later"


class ValveUnderlying:
    """The underlying valve entity with the default opening settings, as the SmartPI valve check reads it."""

    _has_valve_control = False
    _min_opening_degree = 0
    _max_opening_degree = 100
    _max_closing_degree = 100
    _opening_threshold = 0

    def __init__(self) -> None:
        self.percent_open: int | None = None      # last opening sent to the valve


class ValveCommand:
    """The valve command state of one VT thermostat over a valve and its valve."""

    def __init__(self, sim: "Simulation", min_change_percent: float, min_period_min: int) -> None:
        self.sim = sim
        self.dpercent = float(min_change_percent)        # VT _auto_regulation_dpercent
        self.period_min = int(min_period_min)            # VT _auto_regulation_period_min
        self._valve_open_percent: int | None = 0         # thermostat_valve.py: initial 0
        self._last_calculation_timestamp = None
        self.later_gen = 0
        self.later_armed = False
        self.underlying = ValveUnderlying()
        # Set by the simulation: the thermostat's positional calculation (returns nothing), its on_percent, its
        # HVAC mode, the off mode and the cycle scheduler.
        self.calculate: Callable[[], None] | None = None
        self.on_percent: Callable[[], float | None] | None = None
        self.hvac_mode: Callable[[], object] | None = None
        self.hvac_off = None
        self.scheduler = None

    # -- thermostat state --------------------------------------------------------------------------------------------
    @property
    def valve_open_percent(self) -> int:
        """VT ``ThermostatOverValve.valve_open_percent``."""
        if self.hvac_mode() == self.hvac_off or self._valve_open_percent is None:
            return 0
        return self._valve_open_percent

    def _now(self):
        return self.sim.clock.wall_datetime(self.sim.clock.t)

    # -- deferred recalculation ------------------------------------------------------------------------------------
    def stop_recalculate_later(self) -> None:
        if self.later_armed:
            self.later_armed = False
            self.later_gen += 1

    def do_recalculate_later(self) -> None:
        self.sim.counters["valve_recalculate_later"] += 1
        self.stop_recalculate_later()
        self.later_armed = True
        self.later_gen += 1
        self.sim.queue.push(self.sim.clock.t + VALVE_RECALCULATE_LATER_S, Priority.VALVE_LATER, VALVE_LATER,
                            self.later_gen)

    def on_recalculate_later(self, gen: int) -> None:
        """The deferred recalculation fires (``callback_recalculate``)."""
        if gen != self.later_gen or not self.later_armed:
            return
        self.later_armed = False
        self.recalculate()
        current = self.on_percent()
        if self.scheduler is not None and current is not None:
            self.scheduler.apply_valve_update(self.hvac_mode() or self.hvac_off, current)

    # -- ThermostatOverValve.recalculate -----------------------------------------------------------------------------
    def recalculate(self, force: bool = False) -> None:
        self.stop_recalculate_later()
        now = self._now()
        if self._last_calculation_timestamp is not None:
            period = (now - self._last_calculation_timestamp).total_seconds() / 60
            if not force and period < self.period_min:
                self.sim.counters["valve_recalculate_held"] += 1
                self.do_recalculate_later()
                return
        self.calculate()
        current = self.on_percent()
        if current is None:
            return
        self.apply_valve_command_percent(current, force=True)

    # -- valve_command.py ------------------------------------------------------------------------------------------
    def apply_valve_command_percent(self, on_percent: float, force: bool = False) -> float:
        self.stop_recalculate_later()
        new_valve_percent = round(max(0, min(on_percent, 1)) * 100)
        return self._retain_valve_open_percent(new_valve_percent, force)

    def _retain_valve_open_percent(self, new_valve_percent: int, force: bool) -> float:
        if new_valve_percent < self.dpercent:
            new_valve_percent = 0
        if self._valve_open_percent is not None:
            dpercent = new_valve_percent - self.valve_open_percent
            if new_valve_percent > 0 and -1 * self.dpercent <= dpercent < self.dpercent:
                return self.valve_open_percent / 100.0
        if self._valve_open_percent == new_valve_percent:
            return self.valve_open_percent / 100.0
        now = self._now()
        if self._last_calculation_timestamp is not None:
            period = (now - self._last_calculation_timestamp).total_seconds() / 60
            if not force and period < self.period_min:
                self.do_recalculate_later()
                return self.valve_open_percent / 100.0
        self._valve_open_percent = new_valve_percent
        self._last_calculation_timestamp = now
        return self.valve_open_percent / 100.0

    # -- the valve -------------------------------------------------------------------------------------------------
    def set_valve_open_percent(self) -> None:
        """``UnderlyingValve.set_valve_open_percent``: the valve takes the retained opening when it changes."""
        percent = self.valve_open_percent
        if self.underlying.percent_open == percent:
            return
        self.underlying.percent_open = percent
        self.sim.plant.valve_frac = max(0.0, min(100.0, float(percent))) / 100.0

    def turn_off(self) -> None:
        """``UnderlyingValve.turn_off``: the valve closes (the thermostat's command is kept)."""
        self.underlying.percent_open = 0
        self.sim.plant.valve_frac = 0.0
