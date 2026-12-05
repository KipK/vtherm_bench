"""Cells of a description resolved with the catalog."""

from __future__ import annotations

from pathlib import Path

import pytest

from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec

BENCH = """\
name: cell_demo
question: q
algorithm: smartpi
source: demo
reference_arm: current
arms:
  current: {ref: main}
duration_h: 48
seeds: [1, 2]
clock: {start_local: "06:00"}
algorithm_options: {home_position: [47.0, -30.0]}
cells:
  slow_room_outdoor_10c: &room
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "22:00", c: 18.0}]}
    legacy: {noise_stream_key: "old|{seed}", queue_marks_h: [24]}
  slow_room_outdoor_2c: {<<: *room, outdoor: {constant_c: 2.0}}
"""


def _write(tmp_path: Path, text: str) -> Path:
    (tmp_path / "bench.yaml").write_text(text)
    return tmp_path


def test_cells_resolve(tmp_path):
    d = load_description(_write(tmp_path, BENCH))
    assert set(d.cells) == {"slow_room_outdoor_10c", "slow_room_outdoor_2c"} and d.seeds == (1, 2)
    spec = run_spec(d, "current", "slow_room_outdoor_2c", 2)
    assert spec.outdoor.constant_c == 2.0 and spec.duration_s == 48 * 3600.0
    assert spec.room.air_capacity_j_per_c == 2.43e6 and spec.emitter.lags_s == (520.0,)
    assert spec.sensor.noise_half_width_c == 0.02 and spec.actuator.cycle_min == 10.0
    assert spec.noise_key() == "old|2" and spec.queue_marks_s == (86400.0,)
    assert spec.setpoint.initial_c == 20.0 and spec.setpoint.changes[0] == (57600.0, 18.0)
    assert spec.algorithm_options == {"home_position": [47.0, -30.0]}
    assert spec.run_id == "current/slow_room_outdoor_2c/seed_2"


def test_unquoted_clock_time_is_refused(tmp_path):
    with pytest.raises(DescriptionError):
        load_description(_write(tmp_path, BENCH.replace('at: "22:00"', "at: 22:00")))


def test_unknown_cell_key_is_refused(tmp_path):
    with pytest.raises(DescriptionError):
        load_description(_write(tmp_path, BENCH.replace("    outdoor: {constant_c: 10.0}\n",
                                                         "    outdoor: {constant_c: 10.0}\n    sun: none\n")))


def test_handler_mode_defaults_to_product_and_options_follow_the_mode(tmp_path):
    from vtbench.algorithms import get_adapter

    d = load_description(_write(tmp_path, BENCH))
    assert d.handler == "product" and run_spec(d, "current", "slow_room_outdoor_2c", 1).handler == "product"
    adapter = get_adapter("smartpi")
    assert adapter.options({"config": {"smart_pi_deadband": 0.1}}, "product")["config"] == {"smart_pi_deadband": 0.1}
    with pytest.raises(ValueError):
        adapter.options({"room_model": True}, "product")
    with pytest.raises(ValueError):
        adapter.options({"config": {}}, "legacy_bench_replica")
    with pytest.raises(ValueError):
        adapter.options({}, "unknown_mode")
    d = load_description(_write(tmp_path, BENCH.replace("algorithm: smartpi\n",
                                                        "algorithm: smartpi\nhandler: legacy_bench_replica\n")))
    assert run_spec(d, "current", "slow_room_outdoor_2c", 1).handler == "legacy_bench_replica"
