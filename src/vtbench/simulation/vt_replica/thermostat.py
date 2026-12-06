"""VT thermostat replica: the parts of Versatile Thermostat core that drive a proportional algorithm.

- indoor report (``_async_temperature_changed``): EMA and slope updated, then ``recalculate()`` and the handler's
  ``control_heating(force=False)``; an outdoor value change does the same;
- ``recalculate()`` (``ThermostatProp.recalculate``): positional ``calculate(target, current, outdoor, slope,
  hvac_mode, power_shedding=False, off_reason=None)``;
- ``update_states()`` on a setpoint or mode change: ``recalculate()``, ``control_heating(force=True)``, then the
  handler's ``on_state_changed()``;
- the VT periodic control timer (every cycle) calls ``control_heating(force=False)`` with its timestamp;
- a thermostat over a valve (``valve``, ``vt_replica/valve.py``) recalculates as ``ThermostatOverValve.recalculate``
  (period gate, positional calculation with five arguments, the valve command retained); ``update_states`` passes
  its force flag to that recalculation.

The algorithm handler (``calculate`` for the positional recalculation, ``control_heating``, ``on_state_changed``,
``startup``) is given by the algorithm adapter: the product's handler driven through the plugin contract
(``vt_replica/runtime.py``); its own timers run as runtime timers of the Home Assistant stand-ins.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..clock import WALL_ORIGIN
from ..event_queue import Priority
from ..sensor import REPORT_HEARTBEAT, IndoorSensor, OutdoorReading
from .temperature import VtEma, VtSlope

if TYPE_CHECKING:  # pragma: no cover
    from ..run import Simulation


class VtThermostat:
    def __init__(self, sim: "Simulation", sensor: IndoorSensor, outdoor_reading: OutdoorReading,
                 hvac_mode, hvac_off) -> None:
        self.sim = sim
        self.sensor = sensor
        self.outdoor_reading = outdoor_reading
        self.requested_mode = hvac_mode       # the mode the cell runs in (HEAT or COOL)
        self.hvac_mode = hvac_mode
        self.hvac_off = hvac_off
        self.target: float | None = None
        self.handler = None                   # algorithm handler, set by the simulation
        self.scheduler = None
        self.ema = VtEma()
        self.slope = VtSlope()
        self.ema_value: float | None = None
        self.pub_value: float | None = None
        self.pub_time: float | None = None
        self.pub_id = None
        self.ext_value: float | None = None
        self.ext_time: float | None = None    # time of the last outdoor value change
        self.cycle_timer_gen = 0
        self.valve = None                     # ValveCommand of a thermostat over a valve (None: over a switch)

    # -- measurements ----------------------------------------------------------------------------------------------
    def publish(self, t: float, value: float) -> None:
        """A new indoor measurement (new VT measurement id = its datetime)."""
        self.pub_value = value
        self.pub_time = t
        self.pub_id = self.sim.clock.wall_datetime(t)
        ts = WALL_ORIGIN + t
        self.ema_value = self.ema.calc(value, ts)
        self.slope.add(self.ema_value, ts)
        self.sim.counters["reports"] += 1

    def on_sensor(self, t: float) -> None:
        sim = self.sim
        sample = self.sensor.sample(sim.plant.air)
        report = self.sensor.report(t, sample, self.pub_value, self.pub_time)
        if report is not None:
            self.publish(t, sample)
            if report == REPORT_HEARTBEAT:
                sim.counters["heartbeats"] += 1
        new_ext = self.outdoor_reading(sim.outdoor(t))
        if self.pub_time == t:
            self.recalculate()
            self.handler.control_heating(force=False)
        if new_ext != self.ext_value:
            self.ext_value = new_ext
            self.ext_time = t
            self.recalculate()
            self.handler.control_heating(force=False)
        sim.queue.push(t + self.sensor.sampling_s, Priority.SENSOR, "sensor")

    # -- VT calls ----------------------------------------------------------------------------------------------------
    def recalculate(self, force: bool = False) -> None:
        if self.valve is not None:
            self.valve.recalculate(force)
            return
        self.handler.calculate(
            self.target,
            self.pub_value,
            self.ext_value,
            self.slope.last_slope,
            self.hvac_mode or self.hvac_off,
            power_shedding=False,
            off_reason=None,
        )
        if self.hvac_mode != self.hvac_off:
            self.handler.after_control_step()

    def valve_calculate(self) -> None:
        """``ThermostatOverValve.recalculate``'s calculation: five positional arguments."""
        self.handler.calculate(
            self.target,
            self.pub_value,
            self.ext_value,
            self.slope.last_slope,
            self.hvac_mode or self.hvac_off,
        )
        if self.hvac_mode != self.hvac_off:
            self.handler.after_control_step()

    def update_states(self) -> None:
        self.recalculate(force=True)
        self.handler.control_heating(force=True)
        self.handler.on_state_changed()

    def set_target(self, value: float) -> None:
        self.target = value
        self.update_states()

    def device_active(self) -> bool:
        return self.sim.plant.heating

    def device_turn_off(self) -> None:
        if self.valve is not None:
            self.valve.turn_off()
        else:
            self.sim.plant.switch_on = False

    # -- VT periodic control timer ---------------------------------------------------------------------------------
    def start_cycle_timer(self) -> None:
        self.cycle_timer_gen += 1
        self.sim.queue.push(self.sim.clock.t + self.scheduler.cycle_min * 60.0, Priority.VT_CYCLE_TIMER,
                            "vt_cycle_timer", self.cycle_timer_gen)

    def on_cycle_timer(self, t: float, gen: int) -> None:
        if gen != self.cycle_timer_gen:
            return
        self.handler.control_heating(force=False, timestamp=self.sim.clock.wall_datetime(t))
        self.sim.queue.push(t + self.scheduler.cycle_min * 60.0, Priority.VT_CYCLE_TIMER, "vt_cycle_timer",
                            self.cycle_timer_gen)
