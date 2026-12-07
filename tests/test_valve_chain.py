"""The valve chain: VT's opening remap, the mechanical play, the emission curve, the valve moves metric.

Chain of a valve actuator: thermostat whole percent -> VT remap (physical opening) -> play (plug position) -> emission
curve (share of the heater power that reaches the emitter). A plain valve keeps its specification and its results.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import subprocess
import sys
import types
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from vtbench import catalog
from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec
from vtbench.metrics import LIBRARY, MissingChannel, RunData
from vtbench.simulation.clock import SimClock
from vtbench.simulation.event_queue import EventQueue
from vtbench.simulation.recorder import Recorder
from vtbench.simulation.spec import ActuatorSpec, ShapedValveSpec
from vtbench.simulation.vt_replica.valve import (
    ValveCommand,
    ValveUnderlying,
    emission_percent,
    play_after,
    vt_opening_degree,
)

H = 3600.0
ARMS = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"

# Hashes of the catalog entries that existed before the shaped valves: an edit of one would change the run keys.
PLAIN_ENTRY_HASHES = {
    "switch_cycle_10min": "f7da9281dce57e6825fc85f495f5930aef51ebf63bfbb53d2781e5f3052c3e65",
    "switch_cycle_4min": "e05c61a3bdbbc162a88ce9f2bed436bf8be29b50dd92333074550f0f7ca43062",
    "switch_cycle_30min": "16c06434b5b7323cea4b7c78899bae13bb4a0c09647bcd0f4223c2213c1e2c02",
    "valve_whole_percent_cycle_10min": "4f1f19e04feaa168de76a5f4c674de753aab63a22d097cd89855965c6093fbb4",
    "valve_whole_percent_cycle_30min": "c0efc6beaf49e5208fcf8acf8367cc87a07b89781d4f8f8d18e888d063d10ed4",
}

BENCH = """\
name: valve_chain_demo
question: q
algorithm: smartpi
source: demo
reference_arm: current
arms:
  current: {ref: main}
duration_h: 4
seeds: [1]
cells:
  plain:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
  trv:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_trv_7_15_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
  remap:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_linear_6_60_vt_remap_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
"""


def _description(tmp_path: Path, text: str = BENCH):
    (tmp_path / "bench.yaml").write_text(text)
    return load_description(tmp_path)


def _catalog_with(tmp_path, monkeypatch, extra: str) -> None:
    folder = tmp_path / "catalog"
    folder.mkdir()
    for kind in catalog.KINDS:
        (folder / f"{kind}.yaml").write_text((catalog.catalog_dir() / f"{kind}.yaml").read_text())
    with (folder / "actuators.yaml").open("a") as fh:
        fh.write(extra)
    monkeypatch.setenv(catalog.CATALOG_ENV, str(folder))


# -- catalog and specification ---------------------------------------------------------------------------------------------
def test_plain_actuators_keep_their_entries_and_their_specification(tmp_path):
    for name, digest in PLAIN_ENTRY_HASHES.items():
        assert catalog.entry_hash("actuators", name) == digest
    d = _description(tmp_path)
    plain = run_spec(d, "current", "plain", 1).actuator
    # the resolved specification (the run key material) holds exactly the fields it held before shaped valves
    assert type(plain) is ActuatorSpec
    assert set(dataclasses.asdict(plain)) == {"kind", "cycle_min", "valve_min_change_percent", "valve_min_period_min"}


def test_shaped_valve_entries_resolve(tmp_path):
    d = _description(tmp_path)
    trv = run_spec(d, "current", "trv", 1).actuator
    assert isinstance(trv, ShapedValveSpec) and trv.cycle_min == 10.0
    assert trv.emission_curve == ((0.0, 0.0), (7.0, 0.0), (15.0, 90.0), (100.0, 100.0))
    assert trv.backlash_percent is None and trv.min_opening_degree is None
    remap = run_spec(d, "current", "remap", 1).actuator
    assert (remap.min_opening_degree, remap.max_opening_degree) == (6, 60)
    assert remap.opening_threshold is None and remap.max_closing_degree is None
    assert remap.emission_curve == ((0.0, 0.0), (6.0, 0.0), (60.0, 100.0), (100.0, 100.0))
    assert catalog.entry("actuators", "valve_trv_10_22_cycle_10min")["emission_curve"][1:3] == [[10, 0], [22, 90]]
    assert catalog.entry("actuators", "valve_trv_7_15_backlash_1_cycle_10min")["backlash_percent"] == 1.0
    plain_linear = catalog.entry("actuators", "valve_linear_6_60_cycle_10min")
    assert "min_opening_degree" not in plain_linear and plain_linear["emission_curve"][-2] == [60, 100]


@pytest.mark.parametrize("fields, message", [
    ("emission_curve: [[0, 0]]", "at least two points"),
    ("emission_curve: [[5, 0], [100, 100]]", "start at opening 0"),
    ("emission_curve: [[0, 0], [50, 0], [50, 10], [100, 100]]", "strictly increasing"),
    ("emission_curve: [[0, 0], [50, 80], [100, 60]]", "not decreasing"),
    ("emission_curve: [[0, 0], [100, 120]]", "within 0..100"),
    ("emission_curve: [[0, 0], [100]]", "each point"),
    ("min_opening_degree: 60\n  max_opening_degree: 40", "below max_opening_degree"),
    ("min_opening_degree: 5.5", "whole percent"),
    ("opening_threshold: 120", "whole percent"),
    ("backlash_percent: -1", "backlash_percent"),
])
def test_shaped_valve_fields_are_checked(tmp_path, monkeypatch, fields, message):
    _catalog_with(tmp_path, monkeypatch, f"bad_valve:\n  kind: valve\n  cycle_min: 10.0\n  {fields}\n")
    text = BENCH.replace("valve_trv_7_15_cycle_10min", "bad_valve")
    with pytest.raises(DescriptionError, match=message):
        run_spec(_description(tmp_path, text), "current", "trv", 1)


def test_a_switch_refuses_the_shaped_valve_fields(tmp_path, monkeypatch):
    _catalog_with(tmp_path, monkeypatch, "bad_switch:\n  kind: switch\n  cycle_min: 10.0\n  backlash_percent: 1.0\n")
    text = BENCH.replace("valve_trv_7_15_cycle_10min", "bad_switch")
    with pytest.raises(DescriptionError, match="valve settings"):
        run_spec(_description(tmp_path, text), "current", "trv", 1)


# -- VT's opening remap ----------------------------------------------------------------------------------------------------
def test_default_settings_leave_every_whole_percent_unchanged():
    assert [vt_opening_degree(p, 0, 100, 100, 0) for p in range(101)] == list(range(101))


@pytest.mark.parametrize("settings, raw, expected", [
    # min 6, max 60 (threshold 0, max closing 100): 0 closed, then 6 + 54 x raw/100 rounded
    ((6, 100, 60, 0), 0, 0), ((6, 100, 60, 0), 1, 7), ((6, 100, 60, 0), 42, 29), ((6, 100, 60, 0), 50, 33),
    ((6, 100, 60, 0), 100, 60),
    # a maximal closing degree of 90: the valve never closes below 10
    ((0, 90, 100, 0), 0, 10), ((0, 90, 100, 0), 100, 100),
    # an opening threshold of 20: under it the valve is closed, from it the range min..max is spanned
    ((10, 100, 80, 20), 19, 0), ((10, 100, 80, 20), 20, 10), ((10, 100, 80, 20), 60, 45), ((10, 100, 80, 20), 100, 80),
    # a minimal opening not below the maximal one falls back to the threshold (VT's own guard)
    ((70, 100, 60, 10), 100, 60),
])
def test_remap_hand_computed(settings, raw, expected):
    min_od, max_cd, max_od, threshold = settings
    assert vt_opening_degree(raw, min_od, max_cd, max_od, threshold) == expected


def _vt_function():
    """VT's own ``calculate_opening_closing_degree`` from a VT snapshot of the arm cache (None: no snapshot)."""
    for folder in sorted(ARMS.glob("versatile_thermostat-*")):
        path = folder / "custom_components" / "versatile_thermostat" / "opening_degree_algorithm.py"
        if not path.is_file():
            continue
        saved = {name: sys.modules.get(name) for name in ("vtherm_api", "vtherm_api.log_collector")}
        stub = types.ModuleType("vtherm_api.log_collector")
        stub.get_vtherm_logger = lambda name: types.SimpleNamespace(debug=lambda *a, **k: None)
        sys.modules["vtherm_api"] = types.ModuleType("vtherm_api")
        sys.modules["vtherm_api.log_collector"] = stub
        try:
            spec = importlib.util.spec_from_file_location("vt_opening_degree_algorithm", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            for name, value in saved.items():
                if value is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = value
        return module.OpeningClosingDegreeCalculation.calculate_opening_closing_degree
    return None


@pytest.mark.skipif(_vt_function() is None, reason="no VT snapshot with the opening degree algorithm in the cache")
def test_remap_equals_vts_function_on_a_grid_of_settings():
    vt = _vt_function()
    settings = [(mn, mcd, mx, ot) for mn in (0, 6, 10, 30) for mx in (60, 80, 100) for mcd in (100, 90, 50)
                for ot in (0, 5, 20, 100)]
    assert len(settings) == 144
    for mn, mcd, mx, ot in settings:
        for raw in range(101):
            expected = vt(raw, mn, mcd, mx, ot)[0]
            assert vt_opening_degree(raw, mn, mcd, mx, ot) == expected, (mn, mcd, mx, ot, raw)


# -- play and emission -----------------------------------------------------------------------------------------------------
def test_play_follows_the_command_half_the_play_behind_and_holds_inside_it():
    plug = 0.0
    trace = []
    for command in (3, 4, 5, 8, 8, 7, 7.5, 6, 0, 0, 100):
        plug = play_after(plug, float(command), 1.0)
        trace.append(plug)
    # up: 3 -> 2.5, 4 -> 3.5, 5 -> 4.5, 8 -> 7.5, 8 holds; down: 7 holds (inside), 7.5 holds, 6 -> 6.5;
    # the stroke ends are hard stops: 0 closes, 100 opens fully
    assert trace == [2.5, 3.5, 4.5, 7.5, 7.5, 7.5, 7.5, 6.5, 0.0, 0.0, 100.0]
    assert play_after(10.0, 10.4, 1.0) == 10.0 and play_after(10.0, 10.6, 1.0) == pytest.approx(10.1)


def test_emission_is_piecewise_linear_and_clamped():
    curve = ((0.0, 0.0), (7.0, 0.0), (15.0, 90.0), (100.0, 100.0))
    assert emission_percent(curve, 0.0) == 0.0 and emission_percent(curve, 7.0) == 0.0
    assert emission_percent(curve, 11.0) == pytest.approx(45.0) and emission_percent(curve, 15.0) == 90.0
    assert emission_percent(curve, 57.5) == pytest.approx(95.0) and emission_percent(curve, 100.0) == 100.0
    assert emission_percent(curve, -3.0) == 0.0 and emission_percent(curve, 130.0) == 100.0


# -- the valve command with the chain --------------------------------------------------------------------------------------
class _Sim:
    def __init__(self) -> None:
        self.clock, self.queue, self.counters = SimClock(), EventQueue(), Counter()

        class _Plant:
            valve_frac = 0.0

        self.plant = _Plant()


def _shaped(**fields) -> ShapedValveSpec:
    return ShapedValveSpec(kind="valve", cycle_min=10.0, **fields)


def _valve(shape=None, demand=0.5):
    sim = _Sim()
    valve = ValveCommand(sim, 0.0, 0, shape)
    state = {"demand": demand}
    valve.calculate = lambda: None
    valve.on_percent = lambda: state["demand"]
    valve.hvac_mode = lambda: "heat"
    valve.hvac_off = "off"
    return sim, valve, state


def _send(sim, valve, state, demand: float, t: float) -> None:
    sim.clock.t = t
    state["demand"] = demand
    valve.recalculate(force=True)
    valve.set_valve_open_percent()


def test_plain_valve_chain_is_the_linear_whole_percent_valve():
    sim, valve, state = _valve()
    assert (valve.underlying._min_opening_degree, valve.underlying._max_opening_degree,
            valve.underlying._max_closing_degree, valve.underlying._opening_threshold,
            valve.underlying._has_valve_control) == (0, 100, 100, 0, False)
    _send(sim, valve, state, 0.4249, 10.0)
    assert valve.underlying.percent_open == 42 and sim.plant.valve_frac == 0.42
    _send(sim, valve, state, 1.7, 20.0)
    assert sim.plant.valve_frac == 1.0
    assert valve.moves == [[0.0, 0.0, 0.0, 0.0], [10.0, 42.0, 42.0, 42.0], [20.0, 100.0, 100.0, 100.0]]


def test_remap_double_rounding_then_emission():
    shape = _shaped(min_opening_degree=6, max_opening_degree=60, emission_curve=((0.0, 0.0), (6.0, 0.0), (60.0, 100.0),
                                                                                 (100.0, 100.0)))
    sim, valve, state = _valve(shape)
    u = valve.underlying
    assert (u._min_opening_degree, u._max_opening_degree, u._max_closing_degree, u._opening_threshold) == (6, 60, 100, 0)
    assert u._has_valve_control is True
    _send(sim, valve, state, 0.425, 10.0)         # thermostat: round(42.5 float) = 42; remap: 6 + 54 x 0.42 = 28.68 -> 29
    assert valve.valve_open_percent == 42 and u.percent_open == 29
    assert sim.plant.valve_frac == pytest.approx((29 - 6) / 54)
    _send(sim, valve, state, 1.0, 20.0)
    assert u.percent_open == 60 and sim.plant.valve_frac == 1.0
    _send(sim, valve, state, 0.0, 30.0)
    assert u.percent_open == 0 and sim.plant.valve_frac == 0.0
    assert [row[1] for row in valve.moves] == [0.0, 29.0, 60.0, 0.0]


def test_the_valve_check_reads_the_underlying_settings_of_a_vt_default_valve():
    # only the emission curve: VT's default opening settings, no valve control
    sim, valve, _state = _valve(_shaped(emission_curve=((0.0, 0.0), (10.0, 0.0), (100.0, 100.0))))
    assert valve.underlying._has_valve_control is False and valve.remap is False
    # VT's rule: control when the threshold or the max closing degree leave their defaults, or a degree is listed
    assert ValveUnderlying.from_spec(_shaped(max_closing_degree=100, opening_threshold=0))._has_valve_control is False
    assert ValveUnderlying.from_spec(_shaped(max_closing_degree=90))._has_valve_control is True
    assert ValveUnderlying.from_spec(_shaped(opening_threshold=5))._has_valve_control is True
    assert ValveUnderlying.from_spec(_shaped(min_opening_degree=0))._has_valve_control is True


def test_play_and_curve_follow_the_physical_opening_and_the_moves_are_recorded():
    curve = ((0.0, 0.0), (7.0, 0.0), (15.0, 90.0), (100.0, 100.0))
    sim, valve, state = _valve(_shaped(emission_curve=curve, backlash_percent=1.0))
    _send(sim, valve, state, 0.08, 10.0)          # plug 7.5: 0.5 % over the dead zone
    assert valve.plug == 7.5 and sim.plant.valve_frac == pytest.approx(0.9 * 0.5 / 8.0)
    _send(sim, valve, state, 0.07, 20.0)          # a 1 % step back stays inside the play: the plug does not move
    assert valve.plug == 7.5 and valve.underlying.percent_open == 7
    _send(sim, valve, state, 0.06, 30.0)          # now beyond it: plug 6.5, no heat
    assert valve.plug == 6.5 and sim.plant.valve_frac == 0.0
    assert valve.moves == [[0.0, 0.0, 0.0, 0.0], [10.0, 8.0, 7.5, pytest.approx(5.625)],
                           [20.0, 7.0, 7.5, pytest.approx(5.625)], [30.0, 6.0, 6.5, 0.0]]


def test_turn_off_sends_the_remap_of_zero():
    sim, valve, state = _valve(_shaped(max_closing_degree=90))
    _send(sim, valve, state, 0.5, 10.0)
    valve.turn_off()
    assert valve.underlying.percent_open == 10 and sim.plant.valve_frac == pytest.approx(0.10)


def test_recorder_holds_the_valve_arrays_only_for_a_valve():
    rec = Recorder()
    rec.plant_point(0.0, 20.0, 20.0, 0.0, False)
    assert "valve_t" not in rec.arrays(60.0)
    rec.valve_moves = [[0.0, 0.0, 0.0, 0.0], [30.0, 50.0, 49.5, 40.0]]
    arrays = rec.arrays(60.0)
    assert list(arrays["valve_t"]) == [0.0, 30.0] and list(arrays["valve_command"]) == [0.0, 50.0]
    assert list(arrays["valve_plug"]) == [0.0, 49.5] and list(arrays["valve_heat"]) == [0.0, 40.0]


# -- the valve_moves metric ------------------------------------------------------------------------------------------------
def _moves_run(rows, hours=10.0, backlash=None) -> RunData:
    rows = np.asarray(rows, float)
    arrays = {"valve_t": rows[:, 0] * H, "valve_command": rows[:, 1], "valve_plug": rows[:, 2],
              "valve_heat": rows[:, 3], "grid_t": np.arange(0.0, hours * H + 1e-9, 60.0)}
    actuator = {"kind": "valve"} | ({"backlash_percent": backlash} if backlash else {})
    record = {"run": "a/c/seed_1", "arm": "a", "cell": "c", "seed": 1,
              "spec": {"duration_s": hours * H, "mode": "HEAT", "start_local": "06:00", "actuator": actuator}}
    return RunData(record, arrays)


def _call(run, check=True, **params):
    fn = LIBRARY.metrics["valve_moves"]
    if check:
        run.require(fn.requires(params))
    return fn.func(run, **params)


def test_valve_moves_over_a_span():
    # hours, command, plug, heat: 10 -> 12 (1 h) -> 11 (2 h) -> 11.. then 13 (4 h), 9 (6 h) up to the 8 h end of the span
    rows = [[0, 0, 0, 0], [0.5, 10, 10, 10], [1, 12, 12, 12], [2, 11, 11, 11], [4, 13, 13, 13], [6, 9, 9, 9]]
    out = _call(_moves_run(rows), window="span", from_h=1.0, to_h=9.0)
    # in [1, 9): changes at 2 (-1), 4 (+2), 6 (-4); the opening was 12 at 1 h
    assert out["n_windows"] == 1
    assert out["changes_per_h"] == pytest.approx(3 / 8) and out["travel_per_h"] == pytest.approx(7 / 8)
    assert out["reversals_per_h"] == pytest.approx(2 / 8)                       # down-up and up-down
    assert out["mean_opening"] == pytest.approx((12 * 1 + 11 * 2 + 13 * 2 + 9 * 3) / 8)
    assert out["mean_heat"] == out["mean_opening"] and out["plug_moves_per_h"] is None   # no play


def test_valve_moves_counts_plug_moves_with_a_play_and_holds_the_state_at_the_start():
    # the play swallows the 1 % step at 3 h: the command changes, the plug does not
    rows = [[0, 0, 0, 0], [1, 8, 7.5, 5.0], [3, 7, 7.5, 5.0], [5, 5, 5.5, 0.0]]
    out = _call(_moves_run(rows, backlash=1.0), window="span", from_h=2.0, to_h=6.0)
    assert out["changes_per_h"] == pytest.approx(2 / 4) and out["plug_moves_per_h"] == pytest.approx(1 / 4)
    assert out["reversals_per_h"] == 0.0 and out["travel_per_h"] == pytest.approx(3 / 4)
    assert out["mean_opening"] == pytest.approx((8 * 1 + 7 * 2 + 5 * 1) / 4)


def test_valve_moves_over_settled_windows_is_the_median_of_the_windows(monkeypatch):
    from vtbench.metrics import library

    rows = [[0, 0, 0, 0], [1, 10, 10, 10], [2, 20, 20, 20], [3, 10, 10, 10], [6, 20, 20, 20]]
    windows = [{"t_h": 1.0, "dur_h": 2.0}, {"t_h": 4.0, "dur_h": 2.0}, {"t_h": 7.0, "dur_h": 2.0}]
    seen = {}

    def fake_settled(run, **params):
        seen.update(params)
        return windows

    monkeypatch.setattr(library, "settled_windows", fake_settled)
    out = _call(_moves_run(rows), check=False, from_h=0.0, lag_min=3)
    assert seen == {"from_h": 0.0, "lag_min": 3, "integral_terms": False}
    # [1, 3): one change (10 -> 20 at 2 h; the move at 1 h is the state at the start), mean 15; [4, 6): none, 10;
    # [7, 9): none, 20
    assert out["n_windows"] == 3 and out["changes_per_h"] == 0.0 and out["mean_opening"] == pytest.approx(15.0)


def test_valve_moves_needs_the_valve_channels():
    run = RunData({"run": "a/c/seed_1", "arm": "a", "cell": "c", "seed": 1,
                   "spec": {"duration_s": 3600.0, "mode": "HEAT"}}, {"grid_t": np.arange(0.0, 3601.0, 60.0)})
    fn = LIBRARY.metrics["valve_moves"]
    with pytest.raises(MissingChannel, match="valve.t"):
        run.require(fn.requires({"window": "span"}))
    with pytest.raises(ValueError, match="window"):
        fn.requires({"window": "day"})


# -- SmartPI through the plugin contract -----------------------------------------------------------------------------------
def _snapshots() -> list[Path]:
    return sorted(p for p in ARMS.glob("vtherm_smartpi-*")
                  if (p / "custom_components" / "vtherm_smartpi" / "factory.py").is_file())


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


SCRIPT = """\
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
spec = run_spec(load_description(Path(sys.argv[3])), "arm", sys.argv[4], 2701, 0.3)
sim = Simulation(spec, get_adapter("smartpi"))
record = sim.run()
algo = sim.handler.algo
print(json.dumps({
    "curve": type(algo.valve_curve).__name__, "params": str(getattr(algo.valve_curve, "params", None)),
    "check": algo.valve_config_diag, "issues": record["algorithm"]["runtime"]["issues"],
    "task_errors": record["algorithm"]["runtime"]["task_errors"], "moves": len(sim.valve.moves),
}))
"""

SMARTPI_BENCH = """\
name: valve_chain_smartpi
question: q
algorithm: smartpi
source: vtherm_smartpi
reference_arm: arm
arms:
  arm: {ref: main, options: {config: {smart_pi_enable_valve_linearization: true, smart_pi_min_valve: 10.0,
                                       smart_pi_knee_valve: 22.0}}}
clock: {start_local: "06:00"}
algorithm_options: {home_position: [47.0, -30.0]}
cells:
  remap:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_linear_6_60_vt_remap_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "06:05", c: 22.0}]}
  vt_default:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_linear_6_60_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "06:05", c: 22.0}]}
"""


def _run_smartpi(arm, tmp_path, cell):
    (tmp_path / "bench.yaml").write_text(SMARTPI_BENCH)
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(arm), str(_api_root()), str(tmp_path), cell],
                         capture_output=True, text=True, env={**os.environ, "OMP_NUM_THREADS": "1"}, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_smartpi_sees_the_remap_and_takes_the_valve_curve_options(arm, tmp_path):
    result = _run_smartpi(arm, tmp_path, "remap")
    # the curve options of the bench `config` reach the algorithm; the remap is seen by the valve check and raises
    # SmartPI's repair through the Home Assistant stand-ins
    assert result["curve"] == "TwoSlopeValveCurve" and "min_valve=10.0" in result["params"]
    assert "knee_valve=22.0" in result["params"]
    assert result["check"]["opening_remap_active"] is True and result["check"]["issues"] == ["opening_remap"]
    assert any(row[1] == "create" and row[3].startswith("opening_remap") for row in result["issues"])
    assert result["task_errors"] == [] and result["moves"] >= 2


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_smartpi_sees_no_remap_on_a_valve_with_vt_default_settings(arm, tmp_path):
    result = _run_smartpi(arm, tmp_path, "vt_default")
    assert result["check"]["opening_remap_active"] is False and result["check"]["issues"] == []
    assert not any(row[1] == "create" for row in result["issues"])
