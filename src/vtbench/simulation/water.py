"""Hot-water emitter fed by a boiler that can pause (cell key ``water``).

The room keeps its catalog plant and emitter (pure delay, first-order lags, heater power ``P_ref`` = the plant's
heater power). What the water section adds is a factor on the heat that reaches the emitter, applied at delivery
(after the emitter's pure delay, before its lags, so the lags keep modelling the residual heat release of the
emitter when the flow stops):

    heat input = P_ref x (the actuator command the plant is driven with) x flow x g

- ``flow``: 1 while the burner runs; in a pause 1 with ``pump_during_pause``, else 0.
- ``g`` (``output_factor``): the true output of the emitter at the boiler water temperature ``T_w`` and the room air
  temperature ``T_a``, a share of its reference output. With the supply excess ``s = T_w - T_a`` and the reference
  mean excess ``R = T_ref - H - 20`` (``T_ref`` 75 C radiator / 45 C floor at a room of 20 C, ``H`` = 4 K the half
  drop of the water across the emitter at the reference output), the mean excess ``e`` solves
  ``e = s - H g`` with ``g = (e / R) ** n`` (``n`` = 1.3 radiator, 1.1 floor): the water cools down across the
  emitter by the heat it gives, so the half drop scales with the delivered share. ``g`` = 1 at the reference supply,
  0 when the water is not warmer than the room; there is no upper clamp.
- the boiler water temperature follows the burner state by a first-order law (``heat_lag_s`` towards ``supply_c``
  while the burner runs, ``cool_tau_s`` towards ``idle_c`` in a pause).

Two boilers (``boiler.kind``): ``anticycle`` (the burner runs ``run_min`` then stops ``lockout_min``, repeating from
t = 0, whatever the room does) and ``vt_threshold`` (Versatile Thermostat's central boiler feature: the call
``P_ref x command + other_load_w >= threshold_w`` starts an activation timer of ``activation_delay_s``; the boiler is
turned on only if the call still holds when the timer ends; a call that falls turns it off at once and a new call
starts a fresh delay; the burner then runs while the boiler is on, but not before ``min_off_s`` after it last
stopped). The command of the call is the thermostat's: the opening VT retains for a valve, the algorithm's on percent
for a switch.

Two entities of the simulated Home Assistant: the water sensor (``SENSOR_ENTITY``: the boiler water temperature,
quantised to ``resolution_c``, published on change at most every ``min_interval_s``; it reads the boiler outlet) and
the heating-unavailable binary sensor (``HEATING_UNAVAILABLE_ENTITY``: ``on`` while the burner is off). Their states
are strings, as in Home Assistant. The burner state, flow, thermostat command, water temperature, published sensor
value, ``g`` and the heat input are recorded per plant segment (``water_*`` arrays of the trace: the values in force
during the segment that ends at ``water_t``) and the burner runs in the record (``record.water.burner_runs``).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Callable

from .event_queue import Priority
from .sensor import quantum_decimals
from .spec import VtThresholdBoilerSpec, WaterSensorSpec, WaterSpec

if TYPE_CHECKING:  # pragma: no cover
    from .run import Simulation

# Entity ids of the simulated Home Assistant (neutral names).
SENSOR_ENTITY = "sensor.vtbench_water"
HEATING_UNAVAILABLE_ENTITY = "binary_sensor.vtbench_heating_unavailable"

TICK_S = 60.0                                    # period of the no-op event that keeps the plant steps short
T_REF_C = {"radiator": 75.0, "floor": 45.0}      # supply at which the emitter gives its reference output
EXPONENT = {"radiator": 1.3, "floor": 1.1}       # output against the mean water excess over the room
HALF_DROP_K = 4.0                                # half drop of the water across the emitter at the reference output
REF_ROOM_C = 20.0                                # room temperature of the reference output
DROP_STEPS = 24                                  # fixed-point steps of the half drop (error divided by 4+ each)

WATER_EVENT = "water"               # simulation event kind of the boiler (state machines, activation timer)
WATER_TICK = "water_tick"           # periodic no-op event

# Recorded channels (arrays ``water_<name>`` of the trace, one row per plant segment).
CHANNELS = ("t", "burner", "flow", "command", "temp", "sensor", "g", "heat_w")


def output_factor(emitter: str, water_c: float, room_c: float) -> float:
    """True output of the emitter at the boiler water temperature and the room air temperature, as a share of its
    reference output (see the module docstring); never negative, finite."""
    n, reference = EXPONENT[emitter], T_REF_C[emitter] - HALF_DROP_K - REF_ROOM_C
    supply_excess = float(water_c) - float(room_c)
    if supply_excess <= 0.0:
        return 0.0
    excess = supply_excess
    for _ in range(DROP_STEPS):
        share = (excess / reference) ** n if excess > 0.0 else 0.0
        excess = supply_excess - HALF_DROP_K * share
    return (excess / reference) ** n if excess > 0.0 else 0.0


class Boiler:
    """Burner state machine and boiler water temperature. Time only moves through the calls: ``on_event`` at the
    scheduled events (``push(t, data)`` schedules one), ``evaluate`` after each handled event of the simulation."""

    def __init__(self, spec: WaterSpec, heater_power_w: float, push: Callable[[float, tuple], None]) -> None:
        self.spec = spec
        self.kind = spec.boiler.kind
        self.power_w = float(heater_power_w)
        self._push = push
        self.burner_on = False
        self.burner_runs: list[list] = []        # [start s, end s or None]
        self._w0 = float(spec.idle_c)            # water temperature at ``_t0`` (first-order law from there)
        self._t0 = 0.0
        self._off_since: float | None = None     # time the burner last stopped (None: never ran)
        # Versatile Thermostat's central boiler (vt_threshold)
        self.boiler_on = False
        self._timer_gen = 0
        self._timer_at: float | None = None
        self._retry_at: float | None = None

    # -- state -------------------------------------------------------------------------------------------------------
    def water_at(self, t: float) -> float:
        spec = self.spec
        target, tau = (spec.supply_c, spec.heat_lag_s) if self.burner_on else (spec.idle_c, spec.cool_tau_s)
        return target + (self._w0 - target) * math.exp(-(t - self._t0) / tau)

    @property
    def flow(self) -> float:
        return 1.0 if (self.burner_on or self.spec.pump_during_pause) else 0.0

    def _set_burner(self, t: float, on: bool) -> None:
        if on == self.burner_on:
            return
        self._w0, self._t0 = self.water_at(t), t
        self.burner_on = on
        if on:
            self.burner_runs.append([float(t), None])
        else:
            self.burner_runs[-1][1] = float(t)
            self._off_since = float(t)

    # -- boilers -----------------------------------------------------------------------------------------------------
    def start(self, t: float) -> None:
        """The run starts: the anticycle burner is in its run phase at t = 0."""
        if self.kind == "anticycle":
            self._set_burner(t, True)
            self._push(t + self.spec.boiler.run_min * 60.0, ("anticycle",))

    def on_event(self, t: float, data: tuple, command: float) -> None:
        tag = data[0]
        boiler = self.spec.boiler
        if tag == "anticycle":
            if self.burner_on:
                self._set_burner(t, False)
                self._push(t + boiler.lockout_min * 60.0, ("anticycle",))
            else:
                self._set_burner(t, True)
                self._push(t + boiler.run_min * 60.0, ("anticycle",))
        elif tag == "vt_timer":
            if data[1] != self._timer_gen:
                return
            self._timer_at = None
            if self._called(command):       # the condition must still hold when the delay ends
                self._activate(t)
        elif tag == "vt_retry":
            if self._retry_at is not None and abs(self._retry_at - t) < 1e-9:
                self._retry_at = None
                if self.boiler_on:
                    self._ensure_burner(t)
        else:  # pragma: no cover
            raise ValueError(f"unknown boiler event '{tag}'")

    def _called(self, command: float) -> bool:
        boiler: VtThresholdBoilerSpec = self.spec.boiler
        return self.power_w * float(command) + boiler.other_load_w >= boiler.threshold_w

    def evaluate(self, t: float, command: float) -> None:
        """Versatile Thermostat's central boiler after a change of the thermostat's command (``vt_threshold``)."""
        if self.kind != "vt_threshold":
            return
        boiler: VtThresholdBoilerSpec = self.spec.boiler
        if not self._called(command):
            self._timer_gen += 1                    # a pending activation is cancelled, a later call starts afresh
            self._timer_at = self._retry_at = None
            self.boiler_on = False
            self._set_burner(t, False)
            return
        if self.boiler_on:
            self._ensure_burner(t)
        elif self._timer_at is None:
            if boiler.activation_delay_s > 0.0:
                self._timer_at = t + boiler.activation_delay_s
                self._push(self._timer_at, ("vt_timer", self._timer_gen))
            else:
                self._activate(t)

    def _activate(self, t: float) -> None:
        self.boiler_on = True
        self._ensure_burner(t)

    def _ensure_burner(self, t: float) -> None:
        """The boiler is on: the burner runs, unless it stopped less than ``min_off_s`` ago."""
        if self.burner_on:
            return
        free = None if self._off_since is None else self._off_since + self.spec.boiler.min_off_s
        if free is not None and t < free - 1e-9:
            if self._retry_at != free:
                self._retry_at = free
                self._push(free, ("vt_retry",))
            return
        self._set_burner(t, True)


class WaterSensor:
    """The published water temperature: the boiler water quantised, on change, at most every ``min_interval_s``."""

    def __init__(self, spec: WaterSensorSpec) -> None:
        self.spec = spec
        self.decimals = quantum_decimals(spec.resolution_c)
        self.value: float | None = None
        self.time: float | None = None

    def quantise(self, water_c: float) -> float:
        q = float(self.spec.resolution_c)
        return round(round(water_c / q) * q, self.decimals)

    def update(self, t: float, water_c: float) -> bool:
        """Publish when due; return whether the published value changed."""
        value = self.quantise(water_c)
        if self.value is None:
            self.value, self.time = value, t
            return True
        if value != self.value and t - self.time >= self.spec.min_interval_s - 1e-9:
            self.value, self.time = value, t
            return True
        return False


class WaterSystem:
    """The water section of a run: the boiler, the sensor, the entities and the recording, wired to the simulation."""

    def __init__(self, sim: "Simulation", spec: WaterSpec) -> None:
        self.sim = sim
        self.spec = spec
        self.boiler = Boiler(spec, sim.spec.room.heater_power_w, self._push)
        self.sensor = WaterSensor(spec.sensor)
        self.rows: list[list[float]] = []
        self._last_unavailable: bool | None = None

    def _push(self, t: float, data: tuple) -> None:
        self.sim.queue.push(t, Priority.WATER, WATER_EVENT, data)

    # -- wiring ------------------------------------------------------------------------------------------------------
    def vt_command(self) -> float:
        """The thermostat's actuator command (0..1): the opening VT retains for a valve, the algorithm's on percent
        for a switch."""
        sim = self.sim
        if sim.valve is not None:
            return sim.valve.valve_open_percent / 100.0
        value = sim.handler.runtime.on_percent
        return 0.0 if value is None else float(value)

    def start(self) -> None:
        """Before the handler is attached: the boiler, the first tick, the entities (states exist from t = 0)."""
        self.boiler.start(0.0)
        self.sim.queue.push(TICK_S, Priority.WATER, WATER_TICK)
        self.update_entities()

    def on_event(self, t: float, data: tuple) -> None:
        self.boiler.on_event(t, data, self.vt_command())

    def on_tick(self, t: float) -> None:
        self.sim.queue.push(t + TICK_S, Priority.WATER, WATER_TICK)

    def after_event(self) -> None:
        """After each handled event: the call of the central boiler, then the entities."""
        if self.sim.thermostat is None or self.sim.handler.runtime is None:
            return
        self.boiler.evaluate(self.sim.clock.t, self.vt_command())
        self.update_entities()

    def update_entities(self) -> None:
        t = self.sim.clock.t
        states = self.sim.handler.hass.states
        if self.sensor.update(t, self.boiler.water_at(t)):
            states.set(SENSOR_ENTITY, repr(self.sensor.value))
        unavailable = not self.boiler.burner_on
        if unavailable != self._last_unavailable:
            self._last_unavailable = unavailable
            states.set(HEATING_UNAVAILABLE_ENTITY, "on" if unavailable else "off")

    # -- plant segments ----------------------------------------------------------------------------------------------
    def factor(self, t0: float, t1: float, air_c: float) -> tuple[float, float, float]:
        """(flow x g, flow, g) for the segment ``t0..t1``: the burner state is constant over it, the water
        temperature is taken at its middle, the room air at its start."""
        flow = self.boiler.flow
        g = output_factor(self.spec.emitter, self.boiler.water_at(0.5 * (t0 + t1)), air_c)
        return flow * g, flow, g

    def record_segment(self, t1: float, command: float, flow: float, g: float, heat_ws: float, dt: float) -> None:
        self.rows.append([float(t1), 1.0 if self.boiler.burner_on else 0.0, flow, float(command),
                          self.boiler.water_at(t1), float(self.sensor.value), g, heat_ws / dt])

    def record(self) -> dict:
        return {"burner_runs": [list(r) for r in self.boiler.burner_runs],
                "entities": {"sensor": SENSOR_ENTITY, "heating_unavailable": HEATING_UNAVAILABLE_ENTITY}}
