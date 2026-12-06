"""The event loop of one run: wires the components, holds no metric logic.

Each popped event first advances the plant to its time, in segments of at most one sensor sampling period, the
outdoor temperature and the free gains of a segment taken at its middle; then the event is handled. Events past the
end of the run stop the loop; the plant is then advanced to the end.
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
from .spec import RunSpec
from .thermal_plant import ThermalPlant
from .timed_events import QUEUE_MARK, SERVICE, SETPOINT, schedule_program_events
from .vt_replica.cycle_scheduler import CycleScheduler
from .vt_replica.thermostat import VtThermostat


class Simulation:
    def __init__(self, spec: RunSpec, adapter) -> None:
        if spec.actuator.kind != "switch":
            raise ValueError(f"actuator '{spec.actuator.kind}' is not supported yet")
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

    # -- plant -----------------------------------------------------------------------------------------------------
    def advance_plant(self, t: float) -> None:
        plant = self.plant
        t0 = plant.t
        command = abs(plant.command_w())
        sampling_s = self.sensor.sampling_s
        while plant.t < t - 1e-12:
            seg_end = min(t, plant.t + sampling_s)
            dt = seg_end - plant.t
            mid = plant.t + dt / 2.0
            plant.step(dt, self.outdoor(mid), self.gains(mid))
            plant.t = seg_end
        self.recorder.plant_point(plant.t, plant.air, self.thermostat.target, command * (plant.t - t0), plant.switch_on)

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
        handler = self.handler = self.adapter.create_handler(self, spec)
        heat, cool, off = handler.hvac_modes
        thermostat = self.thermostat = VtThermostat(
            self, self.sensor, self.outdoor_reading, heat if spec.sign > 0 else cool, off)
        thermostat.target = initial
        thermostat.handler = handler
        scheduler = self.scheduler = CycleScheduler(self, spec.actuator.cycle_min, off)
        thermostat.scheduler = scheduler
        handler.attach(thermostat, scheduler)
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
            elif kind == "algorithm_timer":
                handler.on_timer(t, data)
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
            elif kind == QUEUE_MARK:
                pass
            else:  # pragma: no cover
                raise ValueError(f"unknown event kind '{kind}'")
            self._after_event()

    def _record(self, cpu: float, wall: float) -> dict:
        spec = self.spec
        a_true, b_true = self.plant.model_truth()
        return {
            "run": spec.run_id, "arm": spec.arm, "cell": spec.cell, "seed": spec.seed,
            "spec": asdict(spec),
            "truth": {"a": float(a_true), "b": float(b_true),
                      "emitter_first_moment_s": self.plant.response_first_moment_s},
            "setpoint_changes": [[0.0, float(spec.setpoint.initial_c)]] + [[float(t), float(v)] for t, v in spec.setpoint.changes],
            "sampling_phase_s": self.sensor.sampling_phase_s,
            "codes": self.recorder.codes,
            "counters": dict(self.counters),
            "n_calc": len(self.recorder.calc_rows),
            "algorithm": self.handler.summary(a_true, b_true),
            "probes": self.recorder.probes,
            "cpu_s": round(cpu, 1), "wall_s": round(wall, 1),
        }
