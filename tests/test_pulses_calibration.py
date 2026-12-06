"""Features of the pulses and calibration benches: emitter delay changes, per-arm service calls, the learning start,
the pulse, calibration and kept-value metrics, and the calibration request through SmartPI's own handler."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from vtbench import catalog
from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec
from vtbench.metrics import LIBRARY, RunData
from vtbench.simulation.emitter import CommandDelayLine
from vtbench.simulation.spec import EmitterSpec, RoomSpec
from vtbench.simulation.thermal_plant import ThermalPlant

H = 3600.0
TWO_NODE = RoomSpec(kind="two_node", heater_power_w=1500.0, air_capacity_j_per_c=2.0e6, air_outdoor_w_per_c=12.0,
                    mass_capacity_j_per_c=2.0e7, air_mass_w_per_c=150.0, mass_outdoor_w_per_c=10.0)
ARMS = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"


# -- emitter delay -------------------------------------------------------------------------------------------------------
def _plain_delay(changes: list[tuple[float, float]], delay: float, t: float) -> float:
    return next(v for tc, v in reversed(changes) if tc + delay <= t)


def test_delay_line_with_one_delay_is_the_plain_pure_delay():
    rng = np.random.default_rng(5)
    line = CommandDelayLine(170.0)
    line.reset(300.0)
    applied = [(-math.inf, 300.0)]
    t = 0.0
    for _ in range(200):
        command = float(rng.choice([0.0, 1500.0]))
        dt = float(rng.uniform(5.0, 400.0))
        cuts = line.cuts(t, t + dt)
        line.note_step_start(t, command)
        if command != applied[-1][1]:
            applied.append((t, command))
        expected = [tc + 170.0 for tc, _ in applied[1:] if t < tc + 170.0 < t + dt]
        assert line.cuts(t, t + dt) == expected and cuts == [c for c in cuts if c in expected]
        for x in (t, t + dt / 2.0):
            assert line.delayed_command_at(x) == _plain_delay(applied, 170.0, x)
        t += dt


def test_delay_line_longer_delay_holds_the_last_command_until_the_first_later_one_arrives():
    line = CommandDelayLine(100.0)
    line.reset(0.0)
    line.note_step_start(0.0, 1500.0)           # arrives at 100 s
    line.delay_s = 400.0                        # the delay doubles... and more
    line.note_step_start(50.0, 0.0)             # arrives at 450 s
    assert line.delayed_command_at(99.0) == 0.0 and line.delayed_command_at(100.0) == 1500.0
    assert line.delayed_command_at(449.0) == 1500.0 and line.delayed_command_at(450.0) == 0.0
    assert line.cuts(0.0, 500.0) == [100.0, 450.0]


def test_delay_line_shorter_delay_lets_a_later_command_overtake():
    line = CommandDelayLine(400.0)
    line.reset(0.0)
    line.note_step_start(0.0, 1500.0)           # arrives at 400 s
    line.delay_s = 100.0
    line.note_step_start(50.0, 750.0)           # arrives at 150 s: the command of 0 s is never delivered
    assert line.delayed_command_at(149.0) == 0.0 and line.delayed_command_at(150.0) == 750.0
    assert line.delayed_command_at(500.0) == 750.0
    assert line.cuts(0.0, 500.0) == [150.0]
    line.note_step_start(200.0, 750.0)          # prunes what can no longer be delivered
    assert [c[1] for c in line.changes] == [750.0]


def test_plant_change_scales_the_emitter_delay_and_its_truth():
    plant = ThermalPlant(TWO_NODE, EmitterSpec(delay_s=170.0, lags_s=(340.0,)), 1)
    plant.init_steady(20.0, 5.0, 0.0)
    plant.change(emitter_delay_factor=2.0, emitter_lag_factor=2.0)
    assert plant.delay_s == 340.0 and plant.delay_line.delay_s == 340.0 and plant.lags_s == [680.0]
    assert plant.response_first_moment_s == 2 * 510.0
    plant.change(heater_power_factor=0.7)       # relative to the catalog: the delay goes back
    assert plant.delay_s == 170.0 and plant.response_first_moment_s == 510.0


# -- description ---------------------------------------------------------------------------------------------------------
BENCH = """\
name: calibration_demo
question: q
algorithm: smartpi
source: demo
reference_arm: no_request
arms:
  no_request: {ref: main}
  calibration_request: {ref: main}
duration_h: 48
seeds: [1]
cells:
  room:
    plant: two_node_mass_tau_3h_286h
    emitter: delay_170s_lag_340s
    sensor: coarse_0p1_noise_0p05_heartbeat_30min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
    start: {learning_start: direct}
    events:
      - {at_h: 24, service: request_calibration, arms: [calibration_request]}
      - {at_h: 12, plant: {emitter_delay_factor: 2.0, emitter_lag_factor: 2.0}}
"""


def _description(tmp_path: Path, text: str = BENCH):
    (tmp_path / "bench.yaml").write_text(text)
    return load_description(tmp_path)


def test_service_call_of_some_arms_and_delay_factor(tmp_path):
    d = _description(tmp_path)
    assert run_spec(d, "no_request", "room", 1).events == ()
    spec = run_spec(d, "calibration_request", "room", 1)
    assert spec.events == ((24 * H, "request_calibration", {}),)
    assert spec.plant_changes == ((12 * H, {"emitter_delay_factor": 2.0, "emitter_lag_factor": 2.0}),)
    assert spec.start.learning_start == "direct"
    # the 0.1 C sensor ported from the old chain: reported on every change of its value, heartbeat 30 min
    assert spec.sensor.quantum_c == 0.1 and spec.sensor.noise_half_width_c == 0.05
    assert (spec.sensor.report_delta_c, spec.sensor.min_interval_s, spec.sensor.heartbeat_s) == (0.0, 0.0, 1800.0)
    assert catalog.entry("sensors", "coarse_0p1_noise_0p05_heartbeat_30min")["outdoor_quantum_c"] == 0.1


def test_description_refuses_an_unknown_event_arm_and_learning_start(tmp_path):
    with pytest.raises(DescriptionError, match="unknown arms"):
        _description(tmp_path, BENCH.replace("arms: [calibration_request]", "arms: [other]"))
    with pytest.raises(DescriptionError, match="learning_start"):
        _description(tmp_path, BENCH.replace("learning_start: direct", "learning_start: cold"))


# -- metrics -------------------------------------------------------------------------------------------------------------
FIELDS = ("t", "a", "emitter_lag_s", "values_kept")


def _run(hours: float, calc: dict, record_extra: dict | None = None, air=None) -> RunData:
    grid_t = np.arange(0.0, hours * H + 1e-9, 60.0)
    air = np.full(len(grid_t), 20.0) if air is None else air
    arrays = {"grid_t": grid_t, "grid_air": air.astype(np.float32),
              "grid_setpoint": np.full(len(grid_t), 20.0, np.float32),
              "calc": np.column_stack([np.asarray(calc[f], float) for f in FIELDS]),
              "calc_fields": np.asarray(FIELDS)}
    record = {"run": "arm/cell/seed_1", "arm": "arm", "cell": "cell", "seed": 1,
              "spec": {"duration_s": hours * H, "mode": "HEAT"},
              "truth": {"a": 0.045, "b": 0.0006, "emitter_first_moment_s": 1020.0},
              "truth_timeline": [[0.0, 0.045, 0.0006, 510.0], [10 * H, 0.045, 0.0006, 1020.0]],
              "algorithm": {}, "probes": {}}
    record.update(record_extra or {})
    return RunData(record, arrays)


def call(name: str, run: RunData, **params):
    fn = LIBRARY.metrics[name]
    run.require(fn.requires(params))
    return fn.func(run, **params)


def test_emitter_lag_accuracy_over_the_published_part_and_drift():
    t = np.array([0.0, 5 * H, 15 * H])
    lag = np.array([np.nan, 510.0, 1020.0])     # not published, then the old truth, then the new one (from 10 h)
    run = _run(20.0, {"t": t, "a": np.full(3, 0.045), "emitter_lag_s": lag, "values_kept": np.zeros(3)})
    out = call("model_accuracy", run, parameter="emitter_lag", from_h=0, to_h=20)
    assert out["published_share"] == pytest.approx(0.75)
    # published 5-20 h: right until 10 h, half the new truth until 15 h, right after
    assert out["abs_rel_mean"] == pytest.approx(0.5 * 5 / 15) and out["final_rel"] == 0.0
    drift = call("drift_time", run, parameter="emitter_lag", change_h=10.0)
    assert drift["stay_h"] == pytest.approx(5.0) and drift["stay_censored_h"] == pytest.approx(5.0)
    early = call("drift_time", run, parameter="emitter_lag", change_h=0.0)
    assert early["first_h"] == pytest.approx(15.0) and early["abs_rel_after"] == pytest.approx(0.5 * 10 / 15)
    blank = _run(20.0, {"t": t, "a": np.full(3, 0.045), "emitter_lag_s": np.full(3, np.nan),
                        "values_kept": np.zeros(3)})
    none = call("model_accuracy", blank, parameter="emitter_lag")
    assert none["abs_rel_mean"] is None and none["published_share"] == 0.0
    assert call("drift_time", blank, parameter="emitter_lag", change_h=0.0)["stay_censored_h"] == pytest.approx(20.0)


def test_pulse_comfort_by_kind_and_calibration_outcome():
    air = np.full(int(10 * 60) + 1, 20.0)
    air[60:90] = 20.5          # a learning pulse 1-1.5 h, 0.5 C above
    air[300:330] = 19.0        # a calibration pulse 5-5.5 h, 1 C below
    pulses = [[1 * H, 1.5 * H, 1.1 * H, 1.2 * H, 0.0, 0.0, 1.0, 1.0],
              [5 * H, 5.5 * H, float("nan"), float("nan"), 1.0, 0.0, 0.0, 1.0]]
    calibration = {"requested_s": 4 * H, "started_s": 4 * H, "finished_s": 7 * H, "outcome": "readings agree",
                   "pulses": 2, "applied": ["a", "emitter_lag"]}
    run = _run(10.0, {"t": [0.0], "a": [0.045], "emitter_lag_s": [510.0], "values_kept": [0.0]},
               {"probes": {"pulses": pulses, "calibration": calibration}}, air=air)
    learning = call("pulse_comfort", run, kind="learning", after_min=0)
    assert learning["count"] == 1 and learning["heated"] == 1 and learning["max_above_c"] == pytest.approx(0.5)
    assert learning["minutes_above"] == 30
    cal = call("pulse_comfort", run, kind="calibration", after_min=0)
    assert cal["count"] == 1 and cal["heated"] == 0 and cal["max_below_c"] == pytest.approx(1.0)
    assert call("pulse_comfort", run)["count"] == 2
    out = call("calibration_outcome", run)
    assert out["duration_h"] == pytest.approx(3.0) and out["start_delay_h"] == 0.0 and out["pulses"] == 2
    assert (out["applied_a"], out["applied_b"], out["applied_emitter_lag"]) == (1.0, 0.0, 1.0)
    no_request = _run(10.0, {"t": [0.0], "a": [0.045], "emitter_lag_s": [510.0], "values_kept": [0.0]},
                      {"probes": {"pulses": [], "calibration": None}})
    assert call("calibration_outcome", no_request)["applied_a"] == 0.0


def test_kept_values_against_the_truth_in_force():
    start = {"mode": "direct", "pulses_done": 2, "values_kept": True, "kept_a": 0.0405, "kept_b": None,
             "kept_lag_s": 1122.0}
    run = _run(20.0, {"t": [0.0], "a": [0.045], "emitter_lag_s": [510.0], "values_kept": [1.0]},
               {"algorithm": {"start": start, "values_kept_h": 12.0}})
    out = call("kept_values_accuracy", run)
    assert out["kept"] == 1.0 and out["a_rel"] == pytest.approx(-0.1) and out["b_rel"] is None
    assert out["lag_abs_rel"] == pytest.approx(0.1)          # against the truth in force at 12 h: 1020 s
    blank = _run(20.0, {"t": [0.0], "a": [0.045], "emitter_lag_s": [510.0], "values_kept": [0.0]},
                 {"algorithm": {"start": dict(start, values_kept=False), "values_kept_h": None}})
    assert call("kept_values_accuracy", blank)["kept"] == 0.0


# -- the product's own service path ----------------------------------------------------------------------------------------
SCRIPT = """\
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
spec = run_spec(load_description(Path(sys.argv[3])), "calibration_request", "room", 2701, 1.0)
sim = Simulation(spec, get_adapter("smartpi"))
record = sim.run()
print(json.dumps({"probes": {k: record["probes"][k] for k in ("service_calls", "pulses", "pulse_fields",
                                                              "calibration", "calibration_changes")},
                  "start": record["algorithm"]["start"], "codes": record["codes"],
                  "fields": list(sim.recorder.calc_fields), "events": record["algorithm"]["runtime"]["bus_events"]},
                 default=str))
"""


def _snapshots() -> list[Path]:
    return sorted(p for p in ARMS.glob("vtherm_smartpi-*")
                  if (p / "custom_components" / "vtherm_smartpi" / "smartpi" / "measure_pulse.py").is_file())


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_calibration_request_goes_through_the_handler_service(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH.replace("at_h: 24, service", "at_h: 0.25, service"))
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(arm), str(_api_root()), str(tmp_path)],
                         capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    probes = result["probes"]
    # the request reached SmartPI through its handler: the published answer of the request is recorded
    (call_row,) = probes["service_calls"]
    assert call_row[0] == 900.0 and call_row[1] == "request_calibration" and isinstance(call_row[3], str)
    assert probes["calibration"]["requested_s"] == 900.0
    assert result["events"] >= 1                    # the handler fired its SmartPI event on the bus
    # the direct start's pulses: rows in simulation seconds, published step and count per calculation
    assert probes["pulse_fields"][:2] == ["start_s", "end_s"] and probes["pulses"]
    assert 0.0 <= probes["pulses"][0][0] <= 3600.0
    assert result["start"]["mode"] == "direct" and "values_kept_at" not in result["start"]
    assert "Learning" in result["codes"]["phase"] and {"pulses_done", "emitter_lag_s"} <= set(result["fields"])
