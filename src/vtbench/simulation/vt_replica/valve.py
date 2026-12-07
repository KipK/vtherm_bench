"""VT valve thermostat replica: the valve command of a thermostat over a valve, and the valve it drives.

Reproduces Versatile Thermostat at 5898669 (the commit of the cycle scheduler replica) for the valve command, and, for
the opening-degree remap, the files of the VT checkout named below (their last commit):

- ``ThermostatOverValve.recalculate(force)`` (``thermostat_valve.py``): a pending deferred recalculation is
  cancelled; when the last applied command is less than the regulation period old (and not forced), the
  recalculation is deferred by 20 s (``do_recalculate_later``); otherwise the algorithm's positional calculation
  (five arguments), then the thermostat's ``on_percent`` is applied with ``apply_valve_command_percent(force=True)``;
- ``apply_valve_command_percent`` and ``_retain_valve_open_percent`` (``valve_command.py`` at d48c00a): the command is
  rounded to a whole percent; under the regulation dpercent it is 0; a change smaller than the dpercent keeps the
  current opening; a command less than the regulation period after the last applied one is deferred (unless forced);
  the retained opening is returned as a ratio;
- the deferred recalculation (``do_recalculate_later``, a Home Assistant ``async_call_later`` of 20 s): the
  thermostat recalculates, then the cycle scheduler applies its ``on_percent`` (``apply_valve_update``);
- ``UnderlyingValve.set_valve_open_percent`` and ``_get_controlled_percent`` (``underlyings.py`` at d742c3d): the valve
  takes the thermostat's ``valve_open_percent``, remapped by ``OpeningClosingDegreeCalculation.
  calculate_opening_closing_degree`` (``opening_degree_algorithm.py`` at 66b4315: minimal and maximal opening degree,
  opening threshold, maximal closing degree; ``vt_opening_degree`` below) and clamped to the valve's range 0..100,
  then rounded to a whole percent, sent only when it changes. With the default settings the remap is the identity
  on whole percents (and is not applied).

The valve itself is not VT: the physical opening sent to the valve goes through an optional mechanical play
(``play_after``) and an optional emission curve (``emission_percent``) that gives the share of the heater power
reaching the emitter; without them that share is the opening (linear valve).

Sleep mode and the HVAC off mode of the valve are not simulated (the cells run in HEAT or COOL).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from ..event_queue import Priority

if TYPE_CHECKING:  # pragma: no cover
    from ..run import Simulation
    from ..spec import ShapedValveSpec

VALVE_RECALCULATE_LATER_S = 20.0     # thermostat_valve.py do_recalculate_later: async_call_later(delay=20)
VALVE_LATER = "valve_later"


def vt_opening_degree(raw_valve_open_percent: float, min_opening_degree: float, max_closing_degree: float,
                      max_opening_degree: float, opening_threshold: float) -> int:
    """VT ``OpeningClosingDegreeCalculation.calculate_opening_closing_degree`` (opening degree only), same arithmetic."""
    if min_opening_degree >= max_opening_degree:
        min_opening_degree = opening_threshold
    brut = max(0, min(100, raw_valve_open_percent))
    bvop = brut / 100.0
    min_od = min_opening_degree / 100.0
    max_cd = max_closing_degree / 100.0
    max_od = max_opening_degree / 100.0
    ot = opening_threshold / 100.0
    if bvop >= ot and bvop > 0:
        if ot >= 1:
            degree = max_od
        else:
            slope = (max_od - min_od) / (1 - ot)
            degree = min_od + slope * (bvop - ot)
    else:
        degree = 1 - max_cd
    degree = max(degree, 1 - max_cd)
    return round(degree * 100)


def play_after(plug: float, command: float, play_percent: float) -> float:
    """Plug position after the valve is commanded to ``command`` (both in % of the stroke), for a mechanical play of
    total width ``play_percent``: the classic backlash operator. The plug stays where it is while the command stays
    within half the play of it; a command beyond that drags the plug along, half the play behind the command. The
    stroke ends are hard stops: a command of 0 % closes the plug and a command of 100 % opens it fully."""
    half = play_percent / 2.0
    if command <= 0.0:
        return 0.0
    if command >= 100.0:
        return 100.0
    if command > plug + half:
        return command - half
    if command < plug - half:
        return command + half
    return plug


def emission_percent(curve: tuple[tuple[float, float], ...], opening: float) -> float:
    """Heat share (% of the heater power) at ``opening`` (%): piecewise linear through the curve points."""
    x = max(0.0, min(100.0, opening))
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if x < x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
        if x == x1:
            return y1
    return curve[-1][1]


class ValveUnderlying:
    """The underlying valve entity, with the opening settings the SmartPI valve check reads (VT's private names)."""

    def __init__(self, min_opening_degree: int = 0, max_opening_degree: int = 100, max_closing_degree: int = 100,
                 opening_threshold: int = 0, has_valve_control: bool = False) -> None:
        self._min_opening_degree = min_opening_degree
        self._max_opening_degree = max_opening_degree
        self._max_closing_degree = max_closing_degree
        self._opening_threshold = opening_threshold
        # ThermostatOverValve: true when an opening setting differs from its default or a list of degrees is given
        self._has_valve_control = has_valve_control
        self.percent_open: int | None = None      # last (physical) opening sent to the valve

    @classmethod
    def from_spec(cls, shape: "ShapedValveSpec | None") -> "ValveUnderlying":
        """The valve with the settings of an actuator (VT's defaults for the settings it does not set)."""
        if shape is None:
            return cls()
        control = ((shape.opening_threshold or 0) != 0
                   or (100 if shape.max_closing_degree is None else shape.max_closing_degree) != 100
                   or shape.min_opening_degree is not None or shape.max_opening_degree is not None)
        return cls(min_opening_degree=0 if shape.min_opening_degree is None else shape.min_opening_degree,
                   max_opening_degree=100 if shape.max_opening_degree is None else shape.max_opening_degree,
                   max_closing_degree=100 if shape.max_closing_degree is None else shape.max_closing_degree,
                   opening_threshold=0 if shape.opening_threshold is None else shape.opening_threshold,
                   has_valve_control=control)


class ValveCommand:
    """The valve command state of one VT thermostat over a valve and its valve."""

    def __init__(self, sim: "Simulation", min_change_percent: float, min_period_min: int,
                 shape: "ShapedValveSpec | None" = None) -> None:
        self.sim = sim
        self.dpercent = float(min_change_percent)        # VT _auto_regulation_dpercent
        self.period_min = int(min_period_min)            # VT _auto_regulation_period_min
        self._valve_open_percent: int | None = 0         # thermostat_valve.py: initial 0
        self._last_calculation_timestamp = None
        self.later_gen = 0
        self.later_armed = False
        self.underlying = ValveUnderlying.from_spec(shape)
        # What the valve does with the opening it is sent (None: nothing, the plain linear valve)
        self.remap = shape is not None and any(
            v is not None for v in (shape.min_opening_degree, shape.max_opening_degree, shape.opening_threshold,
                                    shape.max_closing_degree))
        self.play_percent = shape.backlash_percent if shape is not None and shape.backlash_percent else None
        self.emission = shape.emission_curve if shape is not None else None
        self.plug = 0.0                              # plug position (%): the last physical opening, through the play
        # Moves of the valve: [t s, physical opening %, plug position %, heat share %], the first row the closed valve
        self.moves: list[list[float]] = [[0.0, 0.0, 0.0, 0.0]]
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
    def physical_opening(self, percent: int) -> int:
        """VT ``UnderlyingValve._get_controlled_percent``: the opening sent to the valve for the thermostat's one."""
        if not self.remap:
            return percent
        u = self.underlying
        degree = vt_opening_degree(percent, u._min_opening_degree, u._max_closing_degree, u._max_opening_degree,
                                   u._opening_threshold)
        return round(max(0, min(degree, 100)))      # the valve entity's range, 0..100

    def _drive(self, physical: int) -> None:
        """The valve moves to the commanded opening: plug (play), heat share (emission), plant, record."""
        self.plug = play_after(self.plug, float(physical), self.play_percent) if self.play_percent \
            else float(physical)
        heat = max(0.0, min(100.0, self.plug)) if self.emission is None else emission_percent(self.emission, self.plug)
        self.sim.plant.valve_frac = heat / 100.0
        row = [float(self.sim.clock.t), float(physical), float(self.plug), float(heat)]
        if row[1:] != self.moves[-1][1:]:
            self.moves.append(row)

    def set_valve_open_percent(self) -> None:
        """``UnderlyingValve.set_valve_open_percent``: the valve takes the remapped opening when it changes."""
        physical = self.physical_opening(self.valve_open_percent)
        if self.underlying.percent_open == physical:
            return
        self.underlying.percent_open = physical
        self._drive(physical)

    def turn_off(self) -> None:
        """``UnderlyingValve.turn_off``: the valve closes (the thermostat's command is kept); with a maximal closing
        degree it stays at the remap of 0."""
        physical = self.physical_opening(0)
        self.underlying.percent_open = physical
        self._drive(physical)
