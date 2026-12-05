"""Unit tests of the simulation components that do not need an algorithm."""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.linalg import expm

from vtbench.simulation.event_queue import EventQueue, Priority
from vtbench.simulation.programs import daily_setpoint_program
from vtbench.simulation.sensor import REPORT_CHANGE, REPORT_HEARTBEAT, IndoorSensor, OutdoorReading, quantum_decimals
from vtbench.simulation.spec import EmitterSpec, RoomSpec, SensorSpec
from vtbench.simulation.thermal_plant import ThermalPlant
from vtbench.simulation.vt_replica.cycle_scheduler import calculate_cycle_times

ONE_NODE = RoomSpec(kind="one_node", heater_power_w=1000.0, air_capacity_j_per_c=5.0e5, air_outdoor_w_per_c=25.0)
TWO_NODE = RoomSpec(kind="two_node", heater_power_w=1500.0, air_capacity_j_per_c=2.43e6, air_outdoor_w_per_c=7.1,
                    mass_capacity_j_per_c=2.6e7, air_mass_w_per_c=120.0, mass_outdoor_w_per_c=13.3)


def _exact(plant: ThermalPlant, x0: np.ndarray, w: np.ndarray, h: float) -> np.ndarray:
    """Closed form of x' = A x + B w over h with constant w (matrix exponential of the augmented system)."""
    n = len(x0)
    aug = np.zeros((n + 1, n + 1))
    aug[:n, :n] = plant.A
    aug[:n, n] = plant.B @ w
    return (expm(aug * h) @ np.append(x0, 1.0))[:n]


@pytest.mark.parametrize("room", [ONE_NODE, TWO_NODE])
def test_plant_step_matches_closed_form(room):
    plant = ThermalPlant(room, EmitterSpec(delay_s=0.0, lags_s=(300.0, 120.0)), sign=1)
    plant.init_steady(19.0, 5.0, 0.0)
    plant.switch_on = True
    x0 = plant.x.copy()
    plant.step(700.0, 5.0, 0.0)
    expected = _exact(plant, x0, np.array([plant.power_w, 5.0, 0.0]), 700.0)
    assert np.allclose(plant.x, expected, rtol=1e-10, atol=1e-9)


def test_plant_steady_state_is_kept():
    plant = ThermalPlant(TWO_NODE, EmitterSpec(delay_s=70.0, lags_s=(520.0,)), sign=1)
    plant.init_steady(20.0, 10.0, 0.0)
    # the holding power is applied forever before the start: with the delayed command it stays there for 70 s
    air0 = plant.air
    plant.step(60.0, 10.0, 0.0)
    assert plant.air == pytest.approx(air0, abs=1e-9)
    assert air0 == pytest.approx(20.0, abs=1e-9)


def test_plant_delay_is_exact():
    """A command step at t = 0 reaches the emitter at t = delay exactly, whatever the step lengths."""
    a = ThermalPlant(ONE_NODE, EmitterSpec(delay_s=45.0, lags_s=(200.0,)), sign=1)
    b = ThermalPlant(ONE_NODE, EmitterSpec(delay_s=45.0, lags_s=(200.0,)), sign=1)
    for p in (a, b):
        p.init_steady(18.0, 5.0, 0.0)
        p.switch_on = True
    a.step(300.0, 5.0, 0.0)
    for _ in range(30):
        b.step(10.0, 5.0, 0.0)
    assert np.allclose(a.x, b.x, rtol=1e-11, atol=1e-9)
    # nothing delivered changes before the delay
    c = ThermalPlant(ONE_NODE, EmitterSpec(delay_s=45.0, lags_s=(200.0,)), sign=1)
    c.init_steady(18.0, 5.0, 0.0)
    held = c.x[0]
    c.switch_on = True
    c.step(45.0, 5.0, 0.0)
    assert c.x[0] == pytest.approx(held, abs=1e-12)


def test_model_truth_two_node():
    plant = ThermalPlant(TWO_NODE, EmitterSpec(delay_s=70.0, lags_s=(520.0,)), sign=1)
    a, b = plant.model_truth()
    assert a == pytest.approx(60.0 * 1500.0 / 2.43e6)
    assert b == pytest.approx(60.0 * (7.1 + 120.0 * 13.3 / 133.3) / 2.43e6)
    assert plant.response_first_moment_s == 590.0


SENSOR = SensorSpec(sampling_s=10.0, quantum_c=0.01, noise_half_width_c=0.0, report_delta_c=0.01, min_interval_s=30.0,
                    heartbeat_s=600.0, outdoor_quantum_c=0.01, outdoor_decimals=1)


def test_sensor_report_rule():
    s = IndoorSensor(SENSOR, sampling_phase_s=3.0, noise_key="x")
    assert s.sample(20.004) == 20.0 and s.sample(20.006) == 20.01
    # a change is reported only after the minimal interval
    assert s.report(20.0, 20.01, 20.0, 0.0) is None
    assert s.report(30.0, 20.01, 20.0, 0.0) == REPORT_CHANGE
    # no change: heartbeat after 600 s
    assert s.report(599.0, 20.0, 20.0, 0.0) is None
    assert s.report(600.0, 20.0, 20.0, 0.0) == REPORT_HEARTBEAT
    # a change below the report delta is not a change
    coarse = IndoorSensor(SensorSpec(**{**SENSOR.__dict__, "report_delta_c": 0.05}), 3.0, "x")
    assert coarse.report(100.0, 20.03, 20.0, 0.0) is None
    assert coarse.report(100.0, 20.05, 20.0, 0.0) == REPORT_CHANGE


def test_sensor_noise_stream_is_seeded():
    noisy = SensorSpec(**{**SENSOR.__dict__, "noise_half_width_c": 0.02})
    a, b, c = (IndoorSensor(noisy, 3.0, k) for k in ("key|1", "key|1", "key|2"))
    sa = [a.sample(20.0) for _ in range(50)]
    assert sa == [b.sample(20.0) for _ in range(50)]
    assert sa != [c.sample(20.0) for _ in range(50)]
    assert all(abs(v - 20.0) <= 0.02 + 1e-9 for v in sa)


def test_quantum_decimals_and_outdoor_reading():
    assert quantum_decimals(0.01) == 2 and quantum_decimals(0.1) == 1 and quantum_decimals(0.2) == 1
    assert OutdoorReading(SENSOR)(10.04) == 10.0


def test_event_order():
    q = EventQueue()
    q.push(10.0, Priority.CYCLE_END, "cycle_end")
    q.push(10.0, Priority.SENSOR, "sensor")
    q.push(10.0, Priority.PROGRAM, "setpoint", 18.0)
    q.push(10.0, Priority.ALGORITHM_TIMER, "algorithm_timer", 1)
    q.push(10.0, Priority.VT_CYCLE_TIMER, "vt_cycle_timer", 1)
    q.push(10.0, Priority.SWITCH_EDGE, "switch_edge", 1)
    q.push(10.0, Priority.SENSOR, "sensor_second")
    q.push(5.0, Priority.CYCLE_END, "earlier")
    kinds = []
    while q:
        kinds.append(q.pop().kind)
    assert kinds == ["earlier", "setpoint", "sensor", "sensor_second", "vt_cycle_timer", "algorithm_timer",
                     "switch_edge", "cycle_end"]


def test_daily_setpoint_program():
    prog = daily_setpoint_program([("06:00", 20.0), ("22:00", 18.0)], "06:00", 50 * 3600.0)
    assert prog.initial_c == 20.0
    assert prog.changes == ((16 * 3600.0, 18.0), (24 * 3600.0, 20.0), (40 * 3600.0, 18.0), (48 * 3600.0, 20.0))
    late = daily_setpoint_program([("07:30", 21.0), ("23:00", 17.0)], "06:00", 30 * 3600.0)
    assert late.initial_c == 17.0 and late.changes[0] == (1.5 * 3600.0, 21.0)


def test_cycle_times_truncate():
    assert calculate_cycle_times(0.3333, 10.0) == (199, 400, False)
    assert calculate_cycle_times(1.2, 10.0) == (600, 0, False)
    assert calculate_cycle_times(0.01, 10.0, min_on=30) == (0, 600, True)
    assert not math.isnan(calculate_cycle_times(0.0, 10.0)[0])


def test_recorder_grid_takes_last_point_and_interpolates_energy():
    from vtbench.simulation.recorder import Recorder

    rec = Recorder()
    rec.plant_point(30.0, 20.0, 19.0, 0.0, False)
    rec.plant_point(60.0, 20.5, 19.0, 600.0, True)
    rec.plant_point(60.0, 20.5, 21.0, 0.0, True)    # second event at the same time: the setpoint changed
    rec.plant_point(150.0, 21.0, 21.0, 900.0, False)
    g = rec.grid(180.0)
    assert list(g["t"]) == [0.0, 60.0, 120.0, 180.0]
    assert list(g["air"]) == [20.0, 20.5, 20.5, 21.0]
    assert list(g["setpoint"]) == [19.0, 21.0, 21.0, 21.0]
    assert list(g["energy_j"]) == [0.0, 600.0, 1200.0, 1500.0]
