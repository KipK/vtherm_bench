"""Catalog ports, outdoor steps, the VT valve replica, timed plant changes and the old-run comparison."""

from __future__ import annotations

import dataclasses
import json
import os
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from vtbench import catalog
from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.clock import SimClock
from vtbench.simulation.event_queue import EventQueue, Priority
from vtbench.simulation.programs import outdoor_function
from vtbench.simulation.spec import EmitterSpec, OutdoorProgram, RoomSpec
from vtbench.simulation.thermal_plant import ThermalPlant
from vtbench.simulation.vt_replica.valve import VALVE_LATER, VALVE_RECALCULATE_LATER_S, ValveCommand
from vtbench.trace_diff import diff_run

TWO_NODE = RoomSpec(kind="two_node", heater_power_w=1500.0, air_capacity_j_per_c=2.0e6, air_outdoor_w_per_c=12.0,
                    mass_capacity_j_per_c=2.0e7, air_mass_w_per_c=150.0, mass_outdoor_w_per_c=10.0)

BENCH = """\
name: ports_demo
question: q
algorithm: smartpi
source: demo
reference_arm: current
arms:
  current: {ref: main}
duration_h: 480
seeds: [1]
clock: {start_local: "06:00"}
cells:
  mass_room_valve:
    plant: two_node_mass_tau_3h_286h
    emitter: delay_170s_lag_340s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {steps: [{from_h: 0, c: 12.0}, {from_h: 102, c: -5.0}]}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "18:00", c: 19.0}]}
    events: [{at_h: 300, plant: {loss_factor: 1.25}, note: losses up}]
  light_room:
    plant: one_node_light_tau_315min
    emitter: delay_132s_lag_132s
    sensor: precise_0p01_no_noise_heartbeat_5min
    actuator: switch_cycle_4min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
  slow_emitter:
    plant: two_node_mass_tau_3h_286h
    emitter: delay_300s_lag_1500s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
"""


def _description(tmp_path: Path, text: str = BENCH):
    (tmp_path / "bench.yaml").write_text(text)
    return load_description(tmp_path)


# -- catalog and description -------------------------------------------------------------------------------------------
def test_ported_catalog_entries_resolve(tmp_path):
    d = _description(tmp_path)
    spec = run_spec(d, "current", "mass_room_valve", 1)
    assert spec.room.air_capacity_j_per_c == 2.0e6 and spec.room.mass_outdoor_w_per_c == 10.0
    assert spec.emitter == EmitterSpec(delay_s=170.0, lags_s=(340.0,))
    assert spec.actuator.kind == "valve" and spec.actuator.cycle_min == 10.0
    assert (spec.actuator.valve_min_change_percent, spec.actuator.valve_min_period_min) == (0.0, 0)
    assert spec.outdoor == OutdoorProgram(kind="steps", steps=((0.0, 12.0), (102 * 3600.0, -5.0)))
    assert spec.plant_changes == ((300 * 3600.0, {"loss_factor": 1.25}),) and spec.events == ()
    assert spec.setpoint.initial_c == 20.0 and spec.setpoint.changes[:2] == ((43200.0, 19.0), (86400.0, 20.0))
    light = run_spec(d, "current", "light_room", 1)
    assert light.room.kind == "one_node" and light.room.air_outdoor_w_per_c == 30.9
    assert light.emitter.lags_s == (132.0,) and light.actuator.cycle_min == 4.0
    assert light.sensor.noise_half_width_c == 0.0 and light.sensor.heartbeat_s == 300.0
    assert run_spec(d, "current", "slow_emitter", 1).emitter == EmitterSpec(delay_s=300.0, lags_s=(1500.0,))
    a, b = ThermalPlant(spec.room, spec.emitter, 1).model_truth()
    assert a == pytest.approx(0.045) and b == pytest.approx(60.0 * (12.0 + 150.0 * 10.0 / 160.0) / 2.0e6)


def test_a_switch_actuator_refuses_valve_settings(tmp_path, monkeypatch):
    folder = tmp_path / "catalog"
    folder.mkdir()
    for kind in catalog.KINDS:
        (folder / f"{kind}.yaml").write_text((catalog.catalog_dir() / f"{kind}.yaml").read_text())
    with (folder / "actuators.yaml").open("a") as fh:
        fh.write("bad_switch:\n  kind: switch\n  cycle_min: 10.0\n  valve_min_period_min: 5\n")
    monkeypatch.setenv(catalog.CATALOG_ENV, str(folder))
    text = BENCH.replace("actuator: switch_cycle_4min", "actuator: bad_switch")
    with pytest.raises(DescriptionError, match="valve settings"):
        run_spec(_description(tmp_path, text), "current", "light_room", 1)


@pytest.mark.parametrize("edit, message", [
    ("{at_h: 300, plant: {loss_factor: 1.25}, note: losses up}", None),
    ("{at_h: 300, plant: {loss_factor: 0}}", "positive"),
    ("{at_h: 300, plant: {wall_factor: 1.1}}", "wall_factor"),
    ("{at_h: 300, plant: {}}", "at least one factor"),
    ("{at_h: 300, plant: {loss_factor: 1.2}, service: x}", "service"),
])
def test_plant_change_events_are_checked(tmp_path, edit, message):
    text = BENCH.replace("{at_h: 300, plant: {loss_factor: 1.25}, note: losses up}", edit)
    if message is None:
        _description(tmp_path, text)
        return
    with pytest.raises(DescriptionError, match=message):
        _description(tmp_path, text)


@pytest.mark.parametrize("outdoor, message", [
    ("{steps: [{from_h: 1, c: 12.0}]}", "first step starts at 0 h"),
    ("{steps: [{from_h: 0, c: 12.0}, {from_h: 0, c: 1.0}]}", "in order"),
    ("{steps: [{from_h: 0, c: 12.0}], constant_c: 3}", "one program"),
    ("{steps: []}", "non-empty"),
])
def test_outdoor_steps_are_checked(tmp_path, outdoor, message):
    text = BENCH.replace("{steps: [{from_h: 0, c: 12.0}, {from_h: 102, c: -5.0}]}", outdoor)
    with pytest.raises(DescriptionError, match=message):
        _description(tmp_path, text)


def test_outdoor_steps_function():
    f = outdoor_function(OutdoorProgram(kind="steps", steps=((0.0, 12.0), (367200.0, -5.0))))
    assert f(0.0) == 12.0 and f(367199.999) == 12.0 and f(367200.0) == -5.0 and f(1e7) == -5.0
    with pytest.raises(ValueError):
        outdoor_function(OutdoorProgram(kind="steps", steps=((5.0, 12.0),)))


# -- plant change ---------------------------------------------------------------------------------------------------------
def test_plant_change_rebuilds_the_matrices_and_keeps_the_state():
    emitter = EmitterSpec(delay_s=170.0, lags_s=(340.0,))
    plant = ThermalPlant(TWO_NODE, emitter, 1)
    plant.init_steady(20.0, 5.0, 0.0)
    plant.switch_on = True
    for _ in range(40):
        plant.step(60.0, 5.0, 0.0)
    x, a0, b0 = plant.x.copy(), *plant.model_truth()
    plant.change(loss_factor=1.25, heater_power_factor=0.8, emitter_lag_factor=2.0)
    ref = ThermalPlant(dataclasses.replace(TWO_NODE, heater_power_w=1200.0, air_outdoor_w_per_c=15.0,
                                           mass_outdoor_w_per_c=12.5),
                       EmitterSpec(delay_s=170.0, lags_s=(680.0,)), 1)
    for name in ("A", "B", "lam", "V", "Vinv", "M"):
        assert np.array_equal(getattr(plant, name), getattr(ref, name)), name
    assert np.array_equal(plant.x, x)
    a1, b1 = plant.model_truth()
    # the losses to the outdoor scale; the air-mass coupling is kept, so b grows by less than the factor
    assert a1 == pytest.approx(0.8 * a0) and (a1, b1) == ref.model_truth() and b0 < b1 < 1.25 * b0
    assert plant.response_first_moment_s == 170.0 + 680.0
    # the commands still in the delay line deliver with the new power
    assert plant.delay_line.changes[-1][1] == pytest.approx(1200.0)
    # factors are relative to the catalog plant: a second change does not compound
    plant.change(loss_factor=1.25)
    assert plant.model_truth()[1] == b1 and plant.power_w == 1500.0


def test_plant_change_loss_matches_the_old_drift_hook():
    """The old drift hook multiplied kao and kmo by ``ua`` and rebuilt the matrices, keeping the state."""
    plant = ThermalPlant(TWO_NODE, EmitterSpec(delay_s=170.0, lags_s=(340.0,)), 1)
    plant.change(loss_factor=1.25)
    old = ThermalPlant(dataclasses.replace(TWO_NODE, air_outdoor_w_per_c=12.0 * 1.25, mass_outdoor_w_per_c=10.0 * 1.25),
                       EmitterSpec(delay_s=170.0, lags_s=(340.0,)), 1)
    assert np.array_equal(plant.A, old.A) and np.array_equal(plant.M, old.M) and plant.k_eff == old.k_eff
    assert plant.model_truth()[1] == pytest.approx(0.0007961538461538462, rel=1e-12)


# -- valve command ---------------------------------------------------------------------------------------------------------
class _ValveSim:
    def __init__(self) -> None:
        self.clock, self.queue, self.counters = SimClock(), EventQueue(), Counter()

        class _Plant:
            valve_frac = 0.0

        self.plant = _Plant()


def _valve(dpercent=0.0, period_min=0, demand=0.5):
    sim = _ValveSim()
    valve = ValveCommand(sim, dpercent, period_min)
    state = {"demand": demand, "calcs": 0}

    def calculate():
        state["calcs"] += 1

    valve.calculate = calculate
    valve.on_percent = lambda: state["demand"]
    valve.hvac_mode = lambda: "heat"
    valve.hvac_off = "off"
    return sim, valve, state


def test_valve_command_rounds_to_whole_percents_and_drives_the_plant():
    sim, valve, state = _valve(demand=0.4249)
    valve.recalculate(force=True)
    assert valve.valve_open_percent == 42 and state["calcs"] == 1
    valve.set_valve_open_percent()
    assert sim.plant.valve_frac == 0.42 and valve.underlying.percent_open == 42
    assert valve.apply_valve_command_percent(1.7) == 1.0          # clamped to 0..1, then whole percent


def test_valve_dpercent_keeps_small_changes_and_zeroes_small_commands():
    sim, valve, state = _valve(dpercent=5.0)
    assert valve.apply_valve_command_percent(0.30, force=True) == 0.30
    assert valve.apply_valve_command_percent(0.33, force=True) == 0.30       # change 3 < 5: kept
    assert valve.apply_valve_command_percent(0.36, force=True) == 0.36
    assert valve.apply_valve_command_percent(0.04, force=True) == 0.0        # under dpercent: closed


def test_valve_period_defers_the_recalculation_by_20_s():
    sim, valve, state = _valve(period_min=5)
    valve.recalculate(force=True)
    assert valve.valve_open_percent == 50
    sim.clock.t = 60.0
    state["demand"] = 0.7
    valve.recalculate()                         # one minute after the last applied command: deferred
    assert state["calcs"] == 1 and valve.valve_open_percent == 50
    event = sim.queue.pop()
    assert (event.t, event.priority, event.kind) == (60.0 + VALVE_RECALCULATE_LATER_S, Priority.VALVE_LATER,
                                                     VALVE_LATER)
    assert sim.counters["valve_recalculate_held"] == 1
    sim.clock.t = 400.0
    valve.recalculate()                         # past the period: calculated and applied
    assert state["calcs"] == 2 and valve.valve_open_percent == 70
    valve.on_recalculate_later(event.data)      # the deferred call was cancelled by the recalculation
    assert state["calcs"] == 2


def test_valve_closes_on_turn_off_and_reads_zero_when_off():
    sim, valve, state = _valve()
    valve.recalculate(force=True)
    valve.set_valve_open_percent()
    valve.turn_off()
    assert sim.plant.valve_frac == 0.0 and valve.underlying.percent_open == 0
    valve.hvac_mode = lambda: "off"
    assert valve.valve_open_percent == 0


def _api_root() -> Path | None:
    arms = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"
    roots = sorted(arms.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(_api_root() is None, reason="no vtherm_api snapshot in the cache (receipts)")
def test_valve_scheduler_applies_updates_inside_the_cycle_and_weights_the_realised_power(monkeypatch):
    from vtbench.simulation.recorder import Recorder
    from vtbench.simulation.vt_replica.cycle_scheduler import ValveCycleScheduler

    monkeypatch.syspath_prepend(str(_api_root()))
    sim, valve, state = _valve()
    sim.recorder = Recorder()
    scheduler = ValveCycleScheduler(sim, 10.0, "off", valve)
    valve.scheduler = scheduler
    receipts, ends = [], []

    async def on_receipt(receipt):
        receipts.append((receipt.kind.name, receipt.applied_on_percent))

    async def on_end(**kw):
        ends.append(kw["e_eff"])

    scheduler.register_command_receipt_callback(on_receipt)
    scheduler.register_cycle_end_callback(on_end)
    scheduler.start_cycle("heat", 0.255, force=True)
    assert sim.plant.valve_frac == 0.26 and scheduler.running and receipts == [("CYCLE_START", 0.26)]
    sim.clock.t = 300.0
    scheduler.start_cycle("heat", 0.5)          # running, not forced: applied at once, the cycle window kept
    assert sim.plant.valve_frac == 0.5 and receipts[-1] == ("UPDATE", 0.5)
    assert scheduler.trace == [(0.0, 0.26), (300.0, 0.5)]
    sim.clock.t = 600.0
    scheduler.on_cycle_end(scheduler.gen)       # replays the pending command, closes the cycle
    assert ends == [pytest.approx(0.38)] and receipts[-1] == ("CYCLE_START", 0.5)


# -- old-run comparison ----------------------------------------------------------------------------------------------------
def _old_run(folder: Path, block: str, air: np.ndarray, glog: np.ndarray) -> Path:
    (folder / "runs").mkdir(parents=True)
    (folder / "traces").mkdir()
    t = np.arange(len(air)) * 60.0
    np.savez_compressed(folder / "traces" / "k.npz", t=t, air=air, sp=np.full(len(air), 20.0), e_j=np.zeros(len(air)),
                        glog=glog, glog_fields=np.array(["t", "air", "b", "unavail"]))
    (folder / "runs" / "k.json").write_text(json.dumps({block: {"truth": {"a": 0.045}, "knob": {}}, "kp_final": 1.0}))
    return folder / "runs" / "k.json"


def _new_run(folder: Path, air: np.ndarray, calc: np.ndarray) -> Path:
    folder.mkdir(parents=True)
    t = np.arange(len(air)) * 60.0
    np.savez_compressed(folder / "trace.npz", grid_t=t, grid_air=air, grid_setpoint=np.full(len(air), 20.0),
                        grid_energy_j=np.zeros(len(air)), calc=calc, calc_fields=np.array(["t", "air", "b"]))
    (folder / "record.json").write_text(json.dumps({"truth": {"a": 0.045}, "algorithm": {"final": {}}}))
    return folder


def test_diff_traces_reads_the_hu_block_skips_unknown_channels_and_compares_a_prefix(tmp_path):
    air = np.linspace(19.0, 20.0, 121)
    glog = np.array([[0.0, 19.0, 1e-3, 0.0], [3600.0, 19.5, 1e-3, 0.0], [7000.0, 20.0, 2e-3, 1.0]])
    old = _old_run(tmp_path / "old", "hu", air, glog)
    new_air = air.copy()
    new_air[-1] += 0.5
    new = _new_run(tmp_path / "new", new_air[:100], glog[:2, :3].copy())
    res = diff_run(old, new, until_h=1.5)
    assert res.identical, res.lines
    assert any("not compared: unavail" in line for line in res.lines)
    full = diff_run(old, _new_run(tmp_path / "new_full", new_air, glog[:, :3].copy()))
    assert not full.identical and any("grid air" in line for line in full.lines)
    assert any("summary" in line and "absent" in line for line in full.lines)
