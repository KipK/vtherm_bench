"""The event loop of one run: wires the components, holds no metric logic.

Each popped event first advances the plant to its time, in segments of at most one sensor sampling period, the
outdoor temperature and the free gains of a segment taken at its middle; then the event is handled. Events past the
end of the run stop the loop; the plant is then advanced to the end.

The actuator is a switch (``CycleScheduler``) or a valve (``ValveCycleScheduler`` and the thermostat's valve command,
``vt_replica/valve.py``). The truth of the plant (a, b, emitter first moment) is recorded at the start and after each
timed plant change (``truth_timeline``).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import asdict

from .clock import SimClock
from .event_queue import EventQueue, Priority
from .ha_standins import RUNTIME_TIMER, SOFTWARE_TIMER
from .programs import no_gains, outdoor_function
from .recorder import Recorder
from .sensor import IndoorSensor, OutdoorReading
from .spec import RunSpec, ShapedValveSpec
from .thermal_plant import ThermalPlant
from .timed_events import PLANT_CHANGE, QUEUE_MARK, SERVICE, SETPOINT, schedule_program_events
from .vt_replica.cycle_scheduler import CycleScheduler, ValveCycleScheduler
from .vt_replica.thermostat import VtThermostat
from .vt_replica.valve import VALVE_LATER, ValveCommand
from .water import WATER_EVENT, WATER_TICK, WaterSystem

ACTUATOR_KINDS = ("switch", "valve")


class Simulation:
    def __init__(self, spec: RunSpec, adapter) -> None:
        if spec.actuator.kind not in ACTUATOR_KINDS:
            raise ValueError(f"actuator '{spec.actuator.kind}' is not supported (known: {list(ACTUATOR_KINDS)})")
        self.spec = spec
        self.adapter = adapter
        self.clock = SimClock()
        self.queue = EventQueue()
        self.counters: Counter = Counter()
        self.recorder = Recorder()
        self.plant = ThermalPlant(spec.room, spec.emitter, spec.sign)
        self.outdoor = outdoor_function(spec.outdoor)
        self.gains = no_gains
        self.sensor = IndoorSensor(spec.sensor, spec.sampling_phase_s(), spec.noise_key())
        self.outdoor_reading = OutdoorReading(spec.sensor)
        self.duration_s = float(spec.duration_s)
        self.handler = None
        # Called after each handled event and each startup step (the runtime runs its queued tasks there).
        self.after_event_hooks: list = []
        self.thermostat: VtThermostat | None = None
        self.scheduler: CycleScheduler | None = None
        self.valve: ValveCommand | None = None
        self.truth_timeline: list[list[float]] = []    # [t s, a, b, emitter first moment s]
        # Hot-water cell (``water`` section): the boiler, the entities and the factor on the delivered heat.
        self.water: WaterSystem | None = None if spec.water is None else WaterSystem(self, spec.water)
        if self.water is not None:
            self.recorder.water_rows = self.water.rows

    # -- plant -----------------------------------------------------------------------------------------------------
    def advance_plant(self, t: float) -> None:
        plant = self.plant
        t0 = plant.t
        command = abs(plant.command_w())
        sampling_s = self.sensor.sampling_s
        water = self.water
        while plant.t < t - 1e-12:
            seg_end = min(t, plant.t + sampling_s)
            dt = seg_end - plant.t
            mid = plant.t + dt / 2.0
            if water is not None:
                plant.delivery_factor, flow, g = water.factor(plant.t, seg_end, plant.air)
            plant.step(dt, self.outdoor(mid), self.gains(mid))
            plant.t = seg_end
            if water is not None:
                water.record_segment(seg_end, water.vt_command(), flow, g, plant.last_heat_in_ws, dt)
        self.recorder.plant_point(plant.t, plant.air, self.thermostat.target, command * (plant.t - t0), plant.heating)

    def _note_truth(self, t: float) -> None:
        a_true, b_true = self.plant.model_truth()
        self.truth_timeline.append([float(t), float(a_true), float(b_true), float(self.plant.response_first_moment_s)])

    # -- run -------------------------------------------------------------------------------------------------------
    def run(self) -> dict:
        cpu0, wall0 = time.process_time(), time.perf_counter()
        with self.clock.patched_time():
            try:
                self._run()
            finally:
                if self.handler is not None and hasattr(self.handler, "finish"):
                    self.handler.finish()
        cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
        return self._record(cpu, wall)

    def _after_event(self) -> None:
        for hook in self.after_event_hooks:
            hook()

    def _run(self) -> None:
        spec = self.spec
        initial = spec.setpoint.initial_c
        self.plant.init_steady(initial, self.outdoor(0.0), self.gains(0.0))
        self.plant.switch_on = False
        self._note_truth(0.0)
        handler = self.handler = self.adapter.create_handler(self, spec)
        if self.water is not None:
            self.water.start()
        heat, cool, off = handler.hvac_modes
        thermostat = self.thermostat = VtThermostat(
            self, self.sensor, self.outdoor_reading, heat if spec.sign > 0 else cool, off)
        thermostat.target = initial
        thermostat.handler = handler
        if spec.actuator.kind == "valve":
            self.plant.valve_frac = 0.0
            shape = spec.actuator if isinstance(spec.actuator, ShapedValveSpec) else None
            valve = self.valve = ValveCommand(self, spec.actuator.valve_min_change_percent,
                                              spec.actuator.valve_min_period_min, shape)
            self.recorder.valve_moves = valve.moves
            valve.calculate = thermostat.valve_calculate
            valve.on_percent = lambda: handler.runtime.on_percent
            valve.hvac_mode = lambda: thermostat.hvac_mode
            valve.hvac_off = off
            thermostat.valve = valve
            scheduler = self.scheduler = ValveCycleScheduler(self, spec.actuator.cycle_min, off, valve)
            valve.scheduler = scheduler
        else:
            scheduler = self.scheduler = CycleScheduler(self, spec.actuator.cycle_min, off)
        thermostat.scheduler = scheduler
        handler.attach(thermostat, scheduler)
        if self.water is not None:
            self.after_event_hooks.append(self.water.after_event)
        self._after_event()
        thermostat.publish(0.0, self.sensor.quantise(self.plant.air))
        thermostat.ext_value = self.outdoor_reading(self.outdoor(0.0))
        thermostat.ext_time = 0.0
        schedule_program_events(self.queue, spec)
        self.queue.push(self.sensor.sampling_phase_s, Priority.SENSOR, "sensor")
        # VT startup: the periodic control timer (entity added), then the end of VT's startup:
        # update_states (recalculation, forced control, on_state_changed), a recalculation, and the handler's
        # own startup (its periodic timer).
        thermostat.start_cycle_timer()
        thermostat.update_states()
        thermostat.recalculate()
        handler.startup()
        self._after_event()
        self._loop()
        self.advance_plant(self.duration_s)
        self.clock.t = self.duration_s

    def _loop(self) -> None:
        queue, thermostat, scheduler, handler = self.queue, self.thermostat, self.scheduler, self.handler
        while queue:
            t, _priority, _seq, kind, data = queue.pop()
            if t > self.duration_s:
                break
            if kind == SOFTWARE_TIMER:
                self.clock.t = t
                data.fire()
                self._after_event()
                continue
            self.advance_plant(t)
            self.clock.t = t
            if kind == "sensor":
                thermostat.on_sensor(t)
            elif kind == RUNTIME_TIMER:
                data.fire()
            elif kind == "vt_cycle_timer":
                thermostat.on_cycle_timer(t, data)
            elif kind == "switch_edge":
                scheduler.on_switch_edge(data)
            elif kind == "cycle_end":
                scheduler.on_cycle_end(data)
            elif kind == SETPOINT:
                thermostat.set_target(data)
            elif kind == SERVICE:
                handler.call_service(*data)
            elif kind == VALVE_LATER:
                self.valve.on_recalculate_later(data)
            elif kind == PLANT_CHANGE:
                self.plant.change(**data)
                self._note_truth(t)
            elif kind == QUEUE_MARK:
                pass
            elif kind == WATER_EVENT:
                self.water.on_event(t, data)
            elif kind == WATER_TICK:
                self.water.on_tick(t)
            else:  # pragma: no cover
                raise ValueError(f"unknown event kind '{kind}'")
            self._after_event()

    def _record(self, cpu: float, wall: float) -> dict:
        spec = self.spec
        a_true, b_true = self.plant.model_truth()
        water = {} if self.water is None else {"water": self.water.record()}
        return {
            "run": spec.run_id, "arm": spec.arm, "cell": spec.cell, "seed": spec.seed,
            "spec": asdict(spec),
            "truth": {"a": float(a_true), "b": float(b_true),
                      "emitter_first_moment_s": self.plant.response_first_moment_s},
            "truth_timeline": self.truth_timeline,
            "setpoint_changes": [[0.0, float(spec.setpoint.initial_c)]] + [[float(t), float(v)] for t, v in spec.setpoint.changes],
            "sampling_phase_s": self.sensor.sampling_phase_s,
            "codes": self.recorder.codes,
            "counters": dict(self.counters),
            "n_calc": len(self.recorder.calc_rows),
            "algorithm": self.handler.summary(a_true, b_true),
            "probes": self.recorder.probes,
            "cpu_s": round(cpu, 1), "wall_s": round(wall, 1),
            **water,
        }
