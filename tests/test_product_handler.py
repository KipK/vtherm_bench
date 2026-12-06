"""Product handler mode on a real SmartPI snapshot: build and a few control iterations (half an hour simulated).

Each case runs in its own process (one arm per process, as the runner does). Skipped when the arm cache holds no
SmartPI snapshot with a plugin factory (``vtbench snapshot`` builds them).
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
name: product_demo
question: q
algorithm: smartpi
source: vtherm_smartpi
reference_arm: arm
arms:
  arm: {ref: main}
clock: {start_local: "06:00"}
algorithm_options: {home_position: [47.0, -30.0]}
cells:
  slow_room:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "06:20", c: 19.0}]}
  slow_room_valve:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: valve_whole_percent_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "06:05", c: 22.0}]}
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
spec = run_spec(load_description(Path(sys.argv[3])), "arm", sys.argv[4], 2701, 0.5)
sim = Simulation(spec, get_adapter("smartpi"))
record = sim.run()
handler_cls = type(sim.handler.handler)
import custom_components.vtherm_smartpi.handler as handler_module
print(json.dumps({
    "handler_class": f"{handler_cls.__module__}.{handler_cls.__name__}",
    "handler_file": handler_module.__file__,
    "algo_class": type(sim.handler.algo).__name__,
    "n_calc": record["n_calc"], "calc_rows": len(sim.recorder.calc_rows),
    "cycles": len(sim.recorder.cycles), "hourly": len(record["algorithm"]["hourly_learning"]),
    "runtime": record["algorithm"]["runtime"],
    "store_restored": storage.Store is original_store,
    "receipt_callbacks": len(sim.scheduler.receipt_callbacks),
    "valve_mode": sim.scheduler.is_valve_mode,
    "valve_percents": sorted({p for p in [sim.valve.underlying.percent_open]} if sim.valve else []),
    "valve_frac": sim.plant.valve_frac,
    "energy_j": float(sim.recorder.energy_j),
}, default=str))
"""


def _snapshots() -> list[Path]:
    return sorted(p for p in ARMS.glob("vtherm_smartpi-*")
                  if (p / "custom_components" / "vtherm_smartpi" / "factory.py").is_file())


def _api_root() -> Path | None:
    roots = sorted(ARMS.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_product_handler_runs_through_the_plugin_contract(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH)
    env = {**os.environ, "OMP_NUM_THREADS": "1"}
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(arm), str(_api_root()), str(tmp_path), "slow_room"],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    # the product's handler and algorithm, imported from the arm snapshot
    assert result["handler_class"] == "custom_components.vtherm_smartpi.handler.SmartPIHandler"
    assert result["handler_file"].startswith(str(arm))
    assert result["algo_class"] == "SmartPI"
    # VT's recalculations and the handler's controls (indoor reports, its 60 s timer, the setpoint change)
    assert result["n_calc"] == result["calc_rows"] > 100
    assert result["cycles"] >= 2 and result["hourly"] >= 1
    assert result["receipt_callbacks"] == 1
    runtime = result["runtime"]
    assert runtime["task_errors"] == [] and runtime["counters"]["tasks"] > 0
    assert "vtherm_smartpi.vtbench" in runtime["storage_keys"]       # debounced state writes went through the store
    assert runtime["time_zone"] == "Etc/GMT+2"
    assert result["store_restored"]
    assert result["valve_mode"] is False and result["valve_frac"] is None


@pytest.mark.skipif(not _snapshots() or _api_root() is None, reason="no SmartPI or vtherm_api snapshot in the cache")
@pytest.mark.parametrize("arm", _snapshots()[-1:], ids=lambda p: p.name)
def test_product_handler_drives_a_valve_thermostat(arm, tmp_path):
    (tmp_path / "bench.yaml").write_text(BENCH)
    env = {**os.environ, "OMP_NUM_THREADS": "1"}
    out = subprocess.run([sys.executable, "-c", SCRIPT, str(arm), str(_api_root()), str(tmp_path), "slow_room_valve"],
                         capture_output=True, text=True, env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    # the plugin sees a valve scheduler; the valve takes whole percents, the plant the matching share of power
    assert result["valve_mode"] is True and result["receipt_callbacks"] == 1
    assert result["n_calc"] == result["calc_rows"] > 100 and result["cycles"] >= 2
    assert result["runtime"]["task_errors"] == []
    percent = result["valve_percents"][0]
    assert isinstance(percent, int) and result["valve_frac"] == percent / 100.0
    assert result["energy_j"] > 0.0


def test_smartpi_probes_fail_loudly_with_the_arm_and_the_missing_name():
    from types import SimpleNamespace

    from vtbench.algorithms.smartpi import ProbeError, _published, has_internal, internal

    algo = SimpleNamespace(deadband_c=0.05, est=SimpleNamespace(b_meas_hist=[1.0], b_variant="CR"))
    assert internal(algo, "deadband_c", "arm_a") == 0.05
    assert internal(algo, "b_variant", "arm_a") == "CR" and has_internal(algo, "b_variant")
    # an optional probe (b-episode variant) the arm lacks reads as absent
    assert internal(algo, "b_windows_seen", "arm_a", -1) == -1 and not has_internal(algo, "b_held")
    with pytest.raises(ProbeError, match=r"arm arm_a: SmartPI has no 'est\.a_meas_hist' \(internal probe 'a_history'\)"):
        internal(algo, "a_history", "arm_a")
    tree = {"model": {"a": 0.037}}
    assert _published(tree, "model.a", "arm_a") == 0.037
    with pytest.raises(ProbeError, match=r"arm arm_a: SmartPI's published diagnostics have no 'model\.b'"):
        _published(tree, "model.b", "arm_a")
    with pytest.raises(ProbeError, match="no 'power.next_cycle_percent'"):
        _published(tree, "power.next_cycle_percent", "arm_a")
