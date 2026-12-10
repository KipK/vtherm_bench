"""Hot-water cells: schema, physics (output factor, boiler state machines, delivery factor), entities, the SmartPI
option mapping and the metrics. The end-to-end case needs a SmartPI snapshot in the cache (skipped without)."""

from __future__ import annotations

import dataclasses
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from vtbench.algorithms.smartpi import SmartPIAdapter, check_water_option, water_entry_options
from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec
from vtbench.metrics import LIBRARY, RunData
from vtbench.simulation.clock import SimClock
from vtbench.simulation.emitter import CommandDelayLine
from vtbench.simulation.event_queue import EventQueue
from vtbench.simulation.ha_standins import SimConfig, SimHass
from vtbench.simulation.spec import (
    AnticycleBoilerSpec,
    EmitterSpec,
    RoomSpec,
    VtThresholdBoilerSpec,
    WaterRunSpec,
    WaterSensorSpec,
    WaterSpec,
)
from vtbench.simulation.thermal_plant import ThermalPlant
from vtbench.simulation.water import (
    HEATING_UNAVAILABLE_ENTITY,
    SENSOR_ENTITY,
    Boiler,
    WaterSensor,
    WaterSystem,
    output_factor,
)

H = 3600.0
BENCH = """\
name: water_demo
question: q
algorithm: smartpi
source: demo
reference_arm: current
arms:
  current: {ref: main}
duration_h: 48
seeds: [1]
cells:
  loop: &loop
    plant: two_node_slow_heavy_walls
    emitter: delay_170s_lag_340s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {constant_c: 8.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "22:00", c: 18.0}]}
    water:
      emitter: radiator
      supply_c: 55.0
      cool_tau_s: 900.0
      pump_during_pause: off
      boiler: {kind: anticycle, run_min: 8, lockout_min: 10}
  plain:
    plant: two_node_slow_heavy_walls
    emitter: delay_170s_lag_340s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {constant_c: 8.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
"""


def _load(tmp_path: Path, text: str = BENCH):
    (tmp_path / "bench.yaml").write_text(text)
    return load_description(tmp_path)


# -- schema -----------------------------------------------------------------------------------------------------------
def test_water_section_is_resolved_with_its_defaults(tmp_path):
    d = _load(tmp_path)
    spec = run_spec(d, "current", "loop", 1)
    assert isinstance(spec, WaterRunSpec)
    w = spec.water
    assert (w.emitter, w.supply_c, w.heat_lag_s, w.cool_tau_s, w.idle_c, w.pump_during_pause) == \
        ("radiator", 55.0, 120.0, 900.0, 20.0, False)
    assert w.boiler == AnticycleBoilerSpec(run_min=8.0, lockout_min=10.0)
    assert w.sensor == WaterSensorSpec(resolution_c=0.5, min_interval_s=30.0)
    assert "water" in dataclasses.asdict(spec)


def test_plain_run_specification_has_no_water_field(tmp_path):
    spec = run_spec(_load(tmp_path), "current", "plain", 1)
    assert spec.water is None and "water" not in dataclasses.asdict(spec)
    assert type(spec).__name__ == "RunSpec"


def test_water_is_part_of_the_run_inputs(tmp_path):
    a = dataclasses.asdict(run_spec(_load(tmp_path), "current", "loop", 1))
    b = dataclasses.asdict(run_spec(_load(tmp_path, BENCH.replace("supply_c: 55.0", "supply_c: 60.0")), "current",
                                    "loop", 1))
    assert a != b and b["water"]["supply_c"] == 60.0


def test_pump_accepts_yaml_booleans_and_texts(tmp_path):
    on = run_spec(_load(tmp_path, BENCH.replace("pump_during_pause: off", "pump_during_pause: on")), "current",
                  "loop", 1)
    text = run_spec(_load(tmp_path, BENCH.replace("pump_during_pause: off", 'pump_during_pause: "on"')), "current",
                    "loop", 1)
    assert on.water.pump_during_pause is True and text.water.pump_during_pause is True


def test_vt_threshold_boiler_defaults(tmp_path):
    text = BENCH.replace("boiler: {kind: anticycle, run_min: 8, lockout_min: 10}",
                         "boiler: {kind: vt_threshold, threshold_w: 800, other_load_w: 400, activation_delay_s: 120}")
    boiler = run_spec(_load(tmp_path, text), "current", "loop", 1).water.boiler
    assert boiler == VtThresholdBoilerSpec(threshold_w=800.0, other_load_w=400.0, activation_delay_s=120.0,
                                           min_off_s=0.0)


@pytest.mark.parametrize("old,new", [
    ("emitter: radiator", "emitter: convector"),
    ("supply_c: 55.0\n", ""),
    ("supply_c: 55.0", "supply_c: 55.0\n      colour: red"),
    ("cool_tau_s: 900.0", "cool_tau_s: 0"),
    ("pump_during_pause: off", "pump_during_pause: maybe"),
    ("kind: anticycle", "kind: steam"),
    ("run_min: 8", "run_min: 8, speed: 2"),
    ("lockout_min: 10", "lockout_min: -1"),
])
def test_water_section_is_strict(tmp_path, old, new):
    with pytest.raises(DescriptionError):
        _load(tmp_path, BENCH.replace(old, new, 1))


def test_water_cell_must_be_heat(tmp_path):
    with pytest.raises(DescriptionError, match="HEAT"):
        _load(tmp_path, BENCH.replace("  loop: &loop\n", "  loop: &loop\n    mode: COOL\n"))


# -- output factor ----------------------------------------------------------------------------------------------------
def test_output_factor_is_one_at_the_reference_supply():
    assert output_factor("radiator", 75.0, 20.0) == pytest.approx(1.0, abs=1e-9)
    assert output_factor("floor", 45.0, 20.0) == pytest.approx(1.0, abs=1e-9)


def test_output_factor_values_and_limits():
    g = output_factor("radiator", 55.0, 20.0)
    assert 0.55 < g < 0.58
    assert output_factor("radiator", 20.0, 20.0) == 0.0 and output_factor("radiator", 15.0, 20.0) == 0.0
    waters = np.linspace(20.0, 95.0, 40)
    values = [output_factor("radiator", w, 20.0) for w in waters]
    assert all(b >= a for a, b in zip(values, values[1:])) and all(math.isfinite(v) for v in values)
    assert output_factor("radiator", 95.0, 20.0) > 1.0                 # no upper clamp
    # a warmer room takes less; the floor law differs from the radiator's
    assert output_factor("radiator", 55.0, 22.0) < g
    assert output_factor("floor", 35.0, 20.0) != output_factor("radiator", 35.0, 20.0)


def test_output_factor_solves_the_half_drop_fixed_point():
    s = 55.0 - 20.0
    g = output_factor("radiator", 55.0, 20.0)
    e = s - 4.0 * g
    assert (e / 51.0) ** 1.3 == pytest.approx(g, rel=1e-9)


# -- boiler -----------------------------------------------------------------------------------------------------------
def _spec(boiler, *, pump=False, supply=55.0, heat_lag=120.0, cool=900.0, idle=20.0) -> WaterSpec:
    return WaterSpec(emitter="radiator", supply_c=supply, heat_lag_s=heat_lag, cool_tau_s=cool, idle_c=idle,
                     pump_during_pause=pump, boiler=boiler)


class Clockwork:
    """A boiler with an event list instead of a simulation: ``run_to(t)`` pops the events up to t (the command in
    force is ``self.command``)."""

    def __init__(self, spec: WaterSpec, power_w: float = 1500.0) -> None:
        self.q = EventQueue()
        self.command = 0.0
        self.boiler = Boiler(spec, power_w, lambda t, data: self.q.push(t, 0.5, "water", data))
        self.boiler.start(0.0)

    def run_to(self, t_end: float) -> None:
        while self.q:
            t, _p, _s, _k, data = self.q.pop()
            if t > t_end:
                self.q.push(t, _p, _k, data)
                break
            self.boiler.on_event(t, data, self.command)
            self.boiler.evaluate(t, self.command)

    def set_command(self, t: float, command: float) -> None:
        self.run_to(t)
        self.command = command
        self.boiler.evaluate(t, command)


def test_anticycle_burner_program_from_zero():
    c = Clockwork(_spec(AnticycleBoilerSpec(run_min=8, lockout_min=10)))
    c.run_to(3600.0)
    runs = c.boiler.burner_runs
    assert runs[:3] == [[0.0, 480.0], [1080.0, 1560.0], [2160.0, 2640.0]]
    assert c.boiler.burner_on is False and len(runs) == 4 and runs[-1] == [3240.0, 3720.0] or len(runs) == 4


def test_boiler_water_first_order_laws():
    spec = _spec(AnticycleBoilerSpec(run_min=8, lockout_min=10))
    c = Clockwork(spec)
    assert c.boiler.water_at(0.0) == 20.0
    assert c.boiler.water_at(120.0) == pytest.approx(55.0 - 35.0 * math.exp(-1.0))        # burner on: lag 120 s
    c.run_to(480.0)                                                                        # burner stops at 480 s
    w_stop = c.boiler.water_at(480.0)
    assert w_stop == pytest.approx(55.0 - 35.0 * math.exp(-4.0))
    assert c.boiler.water_at(480.0 + 900.0) == pytest.approx(20.0 + (w_stop - 20.0) * math.exp(-1.0))   # tau 900 s


def test_flow_follows_the_burner_and_the_pump():
    off = Clockwork(_spec(AnticycleBoilerSpec(run_min=8, lockout_min=10), pump=False))
    on = Clockwork(_spec(AnticycleBoilerSpec(run_min=8, lockout_min=10), pump=True))
    assert off.boiler.flow == 1.0 and on.boiler.flow == 1.0
    off.run_to(500.0)
    on.run_to(500.0)
    assert off.boiler.flow == 0.0 and on.boiler.flow == 1.0


VT = VtThresholdBoilerSpec(threshold_w=800.0, other_load_w=400.0, activation_delay_s=120.0)


def test_vt_threshold_delays_the_activation():
    c = Clockwork(_spec(VT))
    c.set_command(100.0, 0.30)                      # 450 + 400 = 850 >= 800: the timer starts
    c.run_to(219.0)
    assert not c.boiler.burner_on
    c.run_to(221.0)
    assert c.boiler.burner_on and c.boiler.burner_runs == [[220.0, None]]


def test_vt_threshold_below_the_threshold_never_calls():
    c = Clockwork(_spec(VT))
    c.set_command(100.0, 0.15)                      # 225 + 400 = 625 < 800
    c.run_to(5000.0)
    assert c.boiler.burner_runs == []


def test_vt_threshold_cancels_the_pending_activation_and_restarts_the_delay():
    c = Clockwork(_spec(VT))
    c.set_command(100.0, 0.30)
    c.set_command(150.0, 0.10)                      # the call fell before the delay ended
    c.run_to(400.0)
    assert c.boiler.burner_runs == []
    c.set_command(500.0, 0.30)                      # a new call starts a fresh delay
    c.run_to(619.0)
    assert not c.boiler.burner_on
    c.run_to(621.0)
    assert c.boiler.burner_runs == [[620.0, None]]


def test_vt_threshold_turns_off_at_once():
    c = Clockwork(_spec(VT))
    c.set_command(0.0, 0.50)
    c.run_to(130.0)
    assert c.boiler.burner_on
    c.set_command(300.0, 0.0)
    assert not c.boiler.burner_on and c.boiler.burner_runs == [[120.0, 300.0]]


def test_vt_threshold_zero_delay_and_other_load_alone():
    spec = _spec(VtThresholdBoilerSpec(threshold_w=800.0, other_load_w=900.0, activation_delay_s=0.0))
    c = Clockwork(spec)
    c.boiler.evaluate(0.0, 0.0)
    assert c.boiler.burner_on                       # the other load alone calls, without delay


def test_vt_threshold_minimum_off_time_of_the_burner():
    spec = _spec(VtThresholdBoilerSpec(threshold_w=800.0, other_load_w=400.0, activation_delay_s=0.0, min_off_s=300.0))
    c = Clockwork(spec)
    c.set_command(0.0, 0.5)
    c.set_command(100.0, 0.0)                       # stops at 100 s
    c.set_command(150.0, 0.5)                       # called again 50 s later: held until 400 s
    assert not c.boiler.burner_on
    c.run_to(399.0)
    assert not c.boiler.burner_on
    c.run_to(401.0)
    assert c.boiler.burner_runs == [[0.0, 100.0], [400.0, None]]


def test_vt_threshold_minimum_off_time_forgotten_when_the_call_falls():
    spec = _spec(VtThresholdBoilerSpec(threshold_w=800.0, other_load_w=400.0, activation_delay_s=0.0, min_off_s=300.0))
    c = Clockwork(spec)
    c.set_command(0.0, 0.5)
    c.set_command(100.0, 0.0)
    c.set_command(150.0, 0.5)
    c.set_command(200.0, 0.0)                       # the call fell during the wait: nothing starts at 400 s
    c.run_to(1000.0)
    assert c.boiler.burner_runs == [[0.0, 100.0]]


# -- sensor and entities ----------------------------------------------------------------------------------------------
def test_water_sensor_quantises_and_respects_the_minimum_interval():
    s = WaterSensor(WaterSensorSpec(resolution_c=0.5, min_interval_s=30.0))
    assert s.update(0.0, 20.1) and s.value == 20.0
    assert not s.update(10.0, 20.2)                 # same level
    assert not s.update(20.0, 23.3)                 # a new level, but under 30 s after the last report
    assert s.value == 20.0
    assert s.update(30.0, 23.3) and s.value == 23.5
    assert s.update(70.0, 24.0) and s.value == 24.0


class _FakeSim:
    """What ``WaterSystem`` reads of a simulation."""

    def __init__(self, spec: WaterSpec, command: float = 0.0) -> None:
        self.clock = SimClock()
        self.queue = EventQueue()
        self.spec = SimpleNamespace(room=SimpleNamespace(heater_power_w=1500.0))
        self.valve = SimpleNamespace(valve_open_percent=round(command * 100))
        self.thermostat = object()
        hass = SimHass(self, SimConfig(latitude=47.0, longitude=-30.0, time_zone="Etc/GMT+2"))
        self.handler = SimpleNamespace(hass=hass, runtime=SimpleNamespace(on_percent=command))
        self.water = WaterSystem(self, spec)


def test_entities_are_string_states_of_the_simulated_home_assistant():
    sim = _FakeSim(_spec(AnticycleBoilerSpec(run_min=8, lockout_min=10)))
    with sim.clock.patched_time():
        sim.water.start()
        states = sim.handler.hass.states
        assert states.get(SENSOR_ENTITY).state == "20.0"
        assert states.get(HEATING_UNAVAILABLE_ENTITY).state == "off"       # the anticycle burner runs at t = 0
        sim.clock.t = 480.0
        sim.water.on_event(480.0, ("anticycle",))                          # the burner stops
        sim.water.after_event()
        assert states.get(HEATING_UNAVAILABLE_ENTITY).state == "on"
        assert isinstance(states.get(SENSOR_ENTITY).state, str) and float(states.get(SENSOR_ENTITY).state) > 40.0
        sim.clock.t = 2160.0
        sim.water.on_event(1080.0, ("anticycle",))
        sim.water.after_event()
        assert states.get(HEATING_UNAVAILABLE_ENTITY).state == "off"


def test_the_plant_segment_factor_is_flow_times_output():
    sim = _FakeSim(_spec(AnticycleBoilerSpec(run_min=8, lockout_min=10)))
    with sim.clock.patched_time():
        sim.water.start()
        factor, flow, g = sim.water.factor(300.0, 310.0, 20.0)
        assert flow == 1.0 and factor == g and 0.0 < g < 0.57
        sim.water.boiler.on_event(480.0, ("anticycle",), 0.0)
        factor, flow, g = sim.water.factor(600.0, 610.0, 20.0)
        assert flow == 0.0 and factor == 0.0 and g > 0.0                   # pump off: no flow, g still defined


# -- delivery factor in the plant -------------------------------------------------------------------------------------
ROOM = RoomSpec(kind="one_node", heater_power_w=1000.0, air_capacity_j_per_c=5.0e5, air_outdoor_w_per_c=25.0)


def test_delivery_factor_scales_the_delivered_command_not_the_steady_history():
    emitter = EmitterSpec(delay_s=60.0, lags_s=(200.0,))
    ref, half, zero = (ThermalPlant(ROOM, emitter, sign=1) for _ in range(3))
    for p, f in ((ref, None), (half, 0.5), (zero, 0.0)):
        p.init_steady(18.0, 5.0, 0.0)
        p.delivery_factor = f
    air0 = ref.air
    for p in (ref, half, zero):
        p.valve_frac = 1.0
        p.step(30.0, 5.0, 0.0)                       # still the steady history (the command has not arrived yet)
    assert half.air == pytest.approx(ref.air) and zero.air == pytest.approx(ref.air) and ref.air == pytest.approx(air0)
    for p in (ref, half, zero):
        p.step(600.0, 5.0, 0.0)
    assert ref.air > half.air > zero.air
    # the last 30 s of the steady history (325 W) are not scaled, the rest of the step is
    assert half.last_heat_in_ws == pytest.approx(30.0 * 325.0 + 0.5 * 1000.0 * 570.0)
    assert zero.last_heat_in_ws == pytest.approx(30.0 * 325.0)


def test_delay_line_reports_the_steady_history():
    line = CommandDelayLine(60.0)
    line.reset(200.0)
    line.note_step_start(0.0, 0.0)
    assert line.delivers_history(30.0) and not line.delivers_history(61.0)


# -- SmartPI option -----------------------------------------------------------------------------------------------------
PLUGIN_CONST = SimpleNamespace(
    CONF_SMART_PI_WATER_CURVE="smart_pi_water_curve", CONF_SMART_PI_WATER_EMITTER="smart_pi_water_emitter",
    CONF_SMART_PI_WATER_USE_SENSOR="smart_pi_water_use_sensor", CONF_SMART_PI_WATER_SENSOR="smart_pi_water_sensor",
    CONF_SMART_PI_HEATING_UNAVAILABLE_ENTITY="smart_pi_heating_unavailable_entity")


def test_water_option_is_validated_and_completed():
    assert check_water_option(None) is None
    assert check_water_option({"curve": True}) == {"curve": True, "emitter": "radiator", "use_sensor": False,
                                                   "heating_unavailable": False}
    for bad in ({}, {"curve": "yes"}, {"curve": True, "emitter": "stove"}, {"curve": True, "pump": 1}, [True]):
        with pytest.raises(ValueError):
            check_water_option(bad)


def test_water_option_maps_onto_the_entry_keys():
    on = water_entry_options(check_water_option({"curve": True, "use_sensor": True, "heating_unavailable": True,
                                                  "emitter": "floor"}), PLUGIN_CONST)
    assert on == {"smart_pi_water_curve": True, "smart_pi_water_emitter": "floor", "smart_pi_water_use_sensor": True,
                  "smart_pi_water_sensor": SENSOR_ENTITY, "smart_pi_heating_unavailable_entity": HEATING_UNAVAILABLE_ENTITY}
    off = water_entry_options(check_water_option({"curve": False}), PLUGIN_CONST)
    assert off == {"smart_pi_water_curve": False, "smart_pi_water_emitter": "radiator",
                   "smart_pi_water_use_sensor": False}
    with pytest.raises(ValueError, match="no hot-water option"):
        water_entry_options(check_water_option({"curve": True}), SimpleNamespace())


def test_adapter_refuses_the_option_on_a_cell_without_water(tmp_path):
    adapter = SmartPIAdapter()
    d = _load(tmp_path, BENCH.replace("seeds: [1]", "seeds: [1]\nalgorithm_options: {water: {curve: true}}"))
    adapter.options(d.algorithm_options, d.handler)
    adapter.check_run(run_spec(d, "current", "loop", 1))
    with pytest.raises(ValueError, match="needs a water section"):
        adapter.check_run(run_spec(d, "current", "plain", 1))
    with pytest.raises(ValueError, match="unknown keys"):
        adapter.options({"water": {"curve": True, "colour": 1}})


def test_arm_options_carry_the_water_option(tmp_path):
    text = BENCH.replace("  current: {ref: main}", "  current: {ref: main, options: {water: {curve: true}}}")
    d = _load(tmp_path, text)
    assert run_spec(d, "current", "loop", 1).algorithm_options["water"] == {"curve": True}


# -- metrics ----------------------------------------------------------------------------------------------------------
def _water_run(rows: list[tuple], burner_runs: list, hours: float = 4.0) -> RunData:
    cols = np.array(rows, dtype=float)                       # t, burner, flow, command, heat_w
    arrays = {"water_t": cols[:, 0], "water_burner": cols[:, 1], "water_flow": cols[:, 2],
              "water_command": cols[:, 3], "water_heat_w": cols[:, 4]}
    record = {"run": "a/c/seed_1", "arm": "a", "cell": "c", "seed": 1, "spec": {"duration_s": hours * H},
              "water": {"burner_runs": burner_runs}}
    return RunData(record, arrays)


def _call(name, run, **params):
    fn = LIBRARY.metrics[name]
    run.require(fn.requires(params))
    return fn.func(run, **params)


def test_boiler_calls_counts_starts_and_short_runs():
    run = _water_run([(H, 0, 0, 0, 0)], [[0.0, 200.0], [1000.0, 2000.0], [5000.0, 5100.0], [9000.0, None]])
    out = _call("boiler_calls", run, from_h=0.0)
    assert out["starts"] == 4 and out["short_starts"] == 2             # 200 s and 100 s; the open run is never short
    assert out["on_share"] == pytest.approx((200 + 1000 + 100 + (4 * H - 9000)) / (4 * H))
    late = _call("boiler_calls", run, from_h=1.0)
    assert late["starts"] == 2 and late["short_starts"] == 1
    assert _call("boiler_calls", run, from_h=0.0, short_s=1500.0)["short_starts"] == 3


def test_opening_without_flow_is_time_weighted_by_flow():
    # segments (0..1h flow 1, command 0.2), (1..3h flow 0, command 0.5 then 0.1), (3..4h flow 1, command 0.4)
    rows = [(H, 1, 1, 0.2, 100), (2 * H, 0, 0, 0.5, 0), (3 * H, 0, 0, 0.1, 0), (4 * H, 1, 1, 0.4, 300)]
    out = _call("opening_without_flow", _water_run(rows, []), from_h=0.0)
    assert out["command_no_flow"] == pytest.approx(0.3) and out["command_flow"] == pytest.approx(0.3)
    assert out["no_flow_share"] == pytest.approx(0.5)
    window = _call("opening_without_flow", _water_run(rows, []), from_h=1.0, to_h=2.0)
    assert window["command_no_flow"] == pytest.approx(0.5) and window["command_flow"] is None


def test_heat_delivered_integrates_the_heat_input():
    rows = [(H, 1, 1, 0.2, 1000.0), (2 * H, 0, 0, 0.5, 0.0), (4 * H, 1, 1, 0.4, 500.0)]
    out = _call("heat_delivered", _water_run(rows, []), from_h=0.0)
    assert out["energy_kwh"] == pytest.approx(1.0 + 1.0) and out["mean_w"] == pytest.approx(500.0)
    assert _call("heat_delivered", _water_run(rows, []), from_h=2.0)["energy_kwh"] == pytest.approx(1.0)


# -- end to end (SmartPI snapshot) ------------------------------------------------------------------------------------
ARMS = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"

SCRIPT = """\
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
spec = run_spec(load_description(Path(sys.argv[3])), "current", "loop", 1, 2.0)
sim = Simulation(spec, get_adapter("smartpi"))
record = sim.run()
arrays = sim.recorder.arrays(spec.duration_s)
states = sim.handler.hass.states
print(json.dumps({
    "water": record["algorithm"]["water"], "runs": record["water"]["burner_runs"],
    "rows": len(arrays["water_t"]), "sensor": states.get("sensor.vtbench_water").state,
    "unavailable": states.get("binary_sensor.vtbench_heating_unavailable").state,
    "heat_max": float(arrays["water_heat_w"].max()), "g_max": float(arrays["water_g"].max()),
    "task_errors": record["algorithm"]["runtime"]["task_errors"],
}))
"""


def _snapshots() -> list[Path]:
    return sorted(p for p in ARMS.glob("vtherm_smartpi-*")
                  if (p / "custom_components" / "vtherm_smartpi" / "smartpi" / "water_curve.py").is_file())


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI snapshot with the hot-water option")
def test_smartpi_reads_the_water_entities_end_to_end(tmp_path):
    text = BENCH.replace("  current: {ref: main}", "  current: {ref: main, options: {water: {curve: true, "
                         "use_sensor: true, heating_unavailable: true}}}")
    (tmp_path / "bench.yaml").write_text(text)
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(_snapshots()[-1]), str(_api_root()), str(tmp_path)],
                         capture_output=True, text=True, env={**os.environ, "OMP_NUM_THREADS": "1"}, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result["water"]["mode"] == "with sensor" and result["water"]["emitter"] == "radiator"
    assert result["task_errors"] == [] and result["rows"] > 100
    assert result["runs"][0][0] == 0.0 and 0.0 < result["g_max"] < 0.6 and result["heat_max"] >= 0.0
    assert result["unavailable"] in ("on", "off") and float(result["sensor"]) >= 20.0
