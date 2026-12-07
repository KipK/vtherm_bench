"""VT TPI adapter on a real Versatile Thermostat snapshot: build and three simulated hours with an auto-TPI session.

Runs in its own process (one arm per process, as the runner does). Skipped when the arm cache holds no VT snapshot
with the TPI handler (``vtbench snapshot`` of a ``vt_tpi`` bench builds them).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ARMS = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"

BENCH = """\
name: tpi_demo
question: q
algorithm: vt_tpi
source: versatile_thermostat
reference_arm: arm
arms:
  arm: {ref: main}
algorithm_options:
  config: {tpi_coef_int: 0.6, tpi_coef_ext: 0.0763, auto_tpi_mode: true, heater_heating_time: 5}
cells:
  slow_room:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 5.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "08:00", c: 19.0}]}
    events: [{at_h: 0, service: start_auto_tpi_learning}]
  slow_room_valve:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {constant_c: 5.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "08:00", c: 19.0}]}
    events: [{at_h: 0, service: start_auto_tpi_learning}]
"""

SCRIPT = """\
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from homeassistant.helpers import storage
original_store = storage.Store
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
description = load_description(Path(sys.argv[3]))
spec = run_spec(description, "arm", "slow_room", 2701, 3.0)
sim = Simulation(spec, get_adapter("vt_tpi"))
record = sim.run()
import custom_components.versatile_thermostat.prop_handler_tpi as handler_module
errors = {}
for name, config in (("unknown", {"tpi_coef_int": 0.6, "tpi_coef_ext": 0.01, "no_such_key": 1}),
                     ("owned", {"tpi_coef_int": 0.6, "tpi_coef_ext": 0.01, "cycle_min": 5}),
                     ("missing", {"tpi_coef_int": 0.6})):
    import dataclasses
    bad = dataclasses.replace(spec, algorithm_options={"config": config})
    try:
        Simulation(bad, get_adapter("vt_tpi")).run()
    except ValueError as err:
        errors[name] = str(err)
handler = sim.handler
print(json.dumps({
    "handler_class": f"{type(handler.handler).__module__}.{type(handler.handler).__name__}",
    "handler_file": handler_module.__file__,
    "algo_class": type(handler.algo).__name__,
    "manager_class": type(handler.manager).__name__,
    "n_calc": record["n_calc"], "calc_rows": len(sim.recorder.calc_rows),
    "start_callbacks": len(sim.scheduler.start_callbacks), "end_callbacks": len(sim.scheduler.end_callbacks),
    "algorithm": record["algorithm"], "probes": record["probes"],
    "store_restored": storage.Store is original_store,
    "errors": errors,
}, default=str))
"""


def _snapshots() -> list[Path]:
    return sorted(p for p in ARMS.glob("versatile_thermostat-*")
                  if (p / "custom_components" / "versatile_thermostat" / "prop_handler_tpi.py").is_file())


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no VT or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_tpi_handler_and_auto_tpi_run_as_vt_drives_them(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH)
    env = {**os.environ, "OMP_NUM_THREADS": "1"}
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(arm), str(_api_root()), str(tmp_path)],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    # VT's own handler, algorithm and learning manager, imported from the arm snapshot
    assert result["handler_class"] == "custom_components.versatile_thermostat.prop_handler_tpi.TPIHandler"
    assert result["handler_file"].startswith(str(arm))
    assert (result["algo_class"], result["manager_class"]) == ("TpiAlgorithm", "AutoTpiManager")
    # the learning registered its cycle callbacks (plus the read-only probe at the cycle end)
    assert result["start_callbacks"] == 1 and result["end_callbacks"] == 2
    assert result["n_calc"] == result["calc_rows"] > 100
    algo, probes = result["algorithm"], result["probes"]
    assert probes["service_calls"] == [[0.0, "start_auto_tpi_learning", {"reinitialise": True}]]
    assert algo["session"]["start_h"] is not None and algo["final"]["learning_active"]
    assert len(probes["cycle_ends"]) >= 15
    # the Kext of six times the plant's value is learned down within three hours
    assert algo["final"]["kext_samples"] >= 1 and algo["final"]["kext"] < 0.0763
    assert algo["reference"]["closed_loop_time_min"] == 30.0
    assert abs(algo["reference"]["kext"] - 19.0727 / 1500.0) < 1e-5
    # session start: the configuration entry stops using the central TPI configuration
    assert algo["config_entry_writes"][0][3]["use_tpi_central_config"] is False
    runtime = algo["runtime"]
    assert runtime["task_errors"] == [] and runtime["counters"]["store_writes"] > 10
    assert runtime["storage_keys"] == ["versatile_thermostat.auto_tpi.vtbench"]
    assert result["store_restored"]
    errors = result["errors"]
    assert "unknown VT configuration keys ['no_such_key']" in errors["unknown"]
    assert "['cycle_min'] are set by the cell's actuator" in errors["owned"]
    assert "['tpi_coef_ext'] are required" in errors["missing"]


OBSERVER_SCRIPT = """\
import dataclasses, json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
description = load_description(Path(sys.argv[3]))
spec = run_spec(description, "arm", "slow_room", 2701, 27.0)
options = dict(spec.algorithm_options)
options.update(config={**options["config"], "tpi_coef_ext": 0.0127, "auto_tpi_mode": False}, kint_window_observer=True)
spec = dataclasses.replace(spec, events=(), algorithm_options=options)
sim = Simulation(spec, get_adapter("vt_tpi"))
record = sim.run()
print(json.dumps({"algorithm": record["algorithm"], "probes": record["probes"],
                  "kint_applied": sorted(set(r[6] for r in sim.recorder.calc_rows))}, default=str))
"""


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no VT or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_kint_window_observer_measures_windows_with_kint_held(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH.replace('{at: "08:00", c: 19.0}', '{at: "22:00", c: 18.0}'))
    env = {**os.environ, "OMP_NUM_THREADS": "1"}
    out = subprocess.run([sys.executable, "-c", OBSERVER_SCRIPT, str(arm), str(_api_root()), str(tmp_path)],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    algo, probes = result["algorithm"], result["probes"]
    # the regulation keeps the configured Kint; the thermostat's own manager is not learning
    assert result["kint_applied"] == [0.6] and not algo["final"]["learning_active"]
    assert algo["config_entry_writes"] == [] and algo["product_service_calls"] == []
    observer = algo["kint_window_observer"]
    assert observer["learning_active"] and observer["closed_loop_time_min"] == 30.0
    fields = probes["kint_window_fields"]
    windows = [dict(zip(fields, row)) for row in probes["kint_windows"]]
    learned = [w for w in windows if w["outcome"] == "learned"]
    # the morning rise at 24 h (06:00 of the second day) gives windows; their ratio is the one the observer applied to its own Kint
    assert learned and observer["windows_learned"] == len(learned)
    assert all(24.0 < w["t_start"] / 3600.0 < 27.0 for w in learned)
    for w in learned:
        assert abs(w["kint_after"] / w["kint_before"] - w["step_expected"]) < 1e-9
        assert abs(w["ratio"] - w["target_rate"] / w["rate"]) < 1e-12
    assert learned[0]["kint_before"] == 0.6


VALVE_SCRIPT = """\
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from pathlib import Path
from vtbench.algorithms import get_adapter
from vtbench.description import load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.run import Simulation
spec = run_spec(load_description(Path(sys.argv[3])), "arm", "slow_room_valve", 2701, 3.0)
sim = Simulation(spec, get_adapter("vt_tpi"))
record = sim.run()
print(json.dumps({
    "valve_mode": sim.scheduler.is_valve_mode,
    "start_callbacks": len(sim.scheduler.start_callbacks), "end_callbacks": len(sim.scheduler.end_callbacks),
    "valve_percent": sim.valve.underlying.percent_open, "valve_frac": sim.plant.valve_frac,
    "on_percents": sorted({round(r[5], 6) for r in sim.recorder.calc_rows}),
    "algorithm": record["algorithm"], "probes": record["probes"],
}, default=str))
"""


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no VT or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_tpi_handler_and_auto_tpi_drive_a_valve_thermostat(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH)
    env = {**os.environ, "OMP_NUM_THREADS": "1"}
    out = subprocess.run([sys.executable, "-c", VALVE_SCRIPT, str(arm), str(_api_root()), str(tmp_path)],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    algo, probes = result["algorithm"], result["probes"]
    # VT's valve path: the learning keeps its cycle callbacks on the master cycle of the valve scheduler
    assert result["valve_mode"] is True
    assert result["start_callbacks"] == 1 and result["end_callbacks"] == 2
    assert algo["runtime"]["task_errors"] == [] and algo["final"]["learning_active"]
    assert len(probes["cycle_ends"]) >= 15
    # the TPI command reaches the valve as a whole percent, the plant as the matching share of the heater power
    percent = result["valve_percent"]
    assert isinstance(percent, int) and result["valve_frac"] == percent / 100.0
    assert len(result["on_percents"]) > 10


def test_kint_step_of_each_rule():
    from types import SimpleNamespace

    from vtbench.algorithms.vt_tpi import kint_rule, kint_step

    step = SimpleNamespace(KINT_MAX_STEP=1.15)
    mean = SimpleNamespace(KINT_ESTIMATE_MAX_RATIO=2.0, KINT_COUNT_START=1, KINT_START_WEIGHT=2, KINT_MAX_WEIGHT=50)
    assert kint_rule(step) == "bounded_step" and kint_step(step, 1.15, 7) == 1.15
    assert kint_rule(mean) == "weighted_mean"
    assert kint_step(mean, 2.0, 1) == pytest.approx(2.0 ** (1.0 / 3.0))     # first window: weight 2
    assert kint_step(mean, 2.0, 4) == pytest.approx(2.0 ** (1.0 / 6.0))     # three windows learned: weight 5
    assert kint_step(mean, 2.0, 100) == pytest.approx(2.0 ** (1.0 / 51.0))  # weight capped at 50
    with pytest.raises(ValueError):
        kint_rule(SimpleNamespace())
