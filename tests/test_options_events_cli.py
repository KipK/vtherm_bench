"""Arm and cell options, timed events, the stricter ``validate``, ``clean`` without a freeze, ``diff-runs --ignore``,
the cycle start callbacks of the scheduler replica and the Home Assistant stand-ins added for auto-TPI."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from vtbench.cli import main
from vtbench.description import DescriptionError, load_description
from vtbench.description.cells import run_spec
from vtbench.simulation.clock import run_coroutine

BENCH = """\
name: options_demo
question: q
algorithm: vt_tpi
source: demo
reference_arm: base
arms:
  base: {ref: main}
  weighted: {ref: main, options: {config: {auto_tpi_kext_start_weight: 2}}}
duration_h: 24
seeds: [1]
algorithm_options: {config: {tpi_coef_int: 0.6, auto_tpi_mode: true}}
cells:
  room: &room
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 5.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}]}
    options: {config: {tpi_coef_ext: 0.07}}
    events: [{at_h: 2, service: stop_auto_tpi_learning}, {at_h: 0, service: start_auto_tpi_learning}]
  low_kext: {<<: *room, options: {config: {tpi_coef_ext: 0.003}}}
"""


def _write(tmp_path: Path, text: str) -> Path:
    (tmp_path / "bench.yaml").write_text(text)
    return tmp_path


def test_arm_and_cell_options_merge_and_events_are_sorted(tmp_path):
    d = load_description(_write(tmp_path, BENCH))
    spec = run_spec(d, "weighted", "low_kext", 1)
    assert spec.algorithm_options == {"config": {"tpi_coef_int": 0.6, "auto_tpi_mode": True,
                                                 "auto_tpi_kext_start_weight": 2, "tpi_coef_ext": 0.003}}
    assert run_spec(d, "base", "room", 1).algorithm_options["config"]["tpi_coef_ext"] == 0.07
    assert spec.events == ((0.0, "start_auto_tpi_learning", {}), (7200.0, "stop_auto_tpi_learning", {}))


@pytest.mark.parametrize("edit, message", [
    (lambda s: s.replace("auto_tpi_kext_start_weight: 2", "tpi_coef_ext: 0.01"), "set by both the arm and the cell"),
    (lambda s: s.replace("{at_h: 2,", "{at_h: -1,"), "at_h"),
    (lambda s: s.replace("service: stop_auto_tpi_learning}", "service: stop_auto_tpi_learning, when: now}"),
     "unknown keys"),
    (lambda s: s.replace("options: {config: {tpi_coef_ext: 0.07}}", "options: {config: 0.07}"), "mapping"),
])
def test_option_and_event_errors(tmp_path, edit, message):
    with pytest.raises(DescriptionError, match=message):
        load_description(_write(tmp_path, edit(BENCH)))


@pytest.mark.parametrize("edit, message", [
    (lambda s: s.replace("service: stop_auto_tpi_learning", "service: open_window"), "no service 'open_window'"),
    (lambda s: s.replace("{at_h: 2, service: stop_auto_tpi_learning}",
                         "{at_h: 2, service: start_auto_tpi_learning, data: {reset: true}}"), "unknown data keys"),
    (lambda s: s.replace("plant: two_node_slow_heavy_walls", "plant: no_such_room"), "unknown plant"),
    (lambda s: s.replace("duration_h: 24\n", ""), "duration_h"),
    (lambda s: s.replace("seeds: [1]\n", ""), "seeds"),
    (lambda s: s.replace("algorithm_options: {config:", "algorithm_options: {colour: blue, config:"), "unknown"),
])
def test_validate_checks_options_events_catalog_and_lot_inputs(tmp_path, capsys, edit, message):
    assert main(["validate", str(_write(tmp_path, edit(BENCH)))]) == 2
    assert message in capsys.readouterr().err


def test_validate_accepts_the_bench(tmp_path, capsys):
    assert main(["validate", str(_write(tmp_path, BENCH))]) == 0
    assert "2 arms" in capsys.readouterr().out


def test_clean_refuses_without_freeze(tmp_path, capsys):
    bench = _write(tmp_path, BENCH)
    cache = tmp_path / "cache"
    runs = cache / "runs" / "options_demo" / "pilot"
    runs.mkdir(parents=True)
    config = tmp_path / "config.yaml"
    config.write_text(f"repositories: {{}}\ncache_dir: {cache}\n")
    assert main(["--config", str(config), "clean", str(bench)]) == 1
    assert runs.is_dir() and "no freeze recorded" in capsys.readouterr().out
    assert main(["--config", str(config), "clean", str(bench), "--all"]) == 0
    assert not runs.exists()


def _run_dir(folder: Path, arm: str, value: float) -> Path:
    folder.mkdir(parents=True)
    np.savez_compressed(folder / "trace.npz", grid_air=np.array([20.0, value]))
    record = {"run": f"{arm}/cell/seed_1", "arm": arm, "spec": {"arm": arm, "algorithm_options": {"w": arm}},
              "truth": {"a": 1.0}, "wall_s": 1.0}
    (folder / "record.json").write_text(json.dumps(record))
    return folder


def test_diff_runs_ignores_the_named_record_paths(tmp_path, capsys):
    a = _run_dir(tmp_path / "a", "first", 20.5)
    b = _run_dir(tmp_path / "b", "second", 20.5)
    assert main(["diff-runs", str(a), str(b)]) == 1
    assert main(["diff-runs", str(a), str(b), "--ignore", "run", "--ignore", "arm", "--ignore", "spec.arm",
                 "--ignore", "spec.algorithm_options"]) == 0
    c = _run_dir(tmp_path / "c", "second", 20.6)
    assert main(["diff-runs", str(a), str(c), "--ignore", "run", "--ignore", "arm", "--ignore", "spec"]) == 1
    assert "array grid_air" in capsys.readouterr().out


class _Clock:
    t = 0.0

    def monotonic(self) -> float:
        return 1000.0 + self.t


class _Sim:
    def __init__(self) -> None:
        from collections import Counter

        from vtbench.simulation.event_queue import EventQueue
        from vtbench.simulation.recorder import Recorder

        self.clock, self.queue, self.counters, self.recorder = _Clock(), EventQueue(), Counter(), Recorder()

        class _Plant:
            switch_on = False

        self.plant = _Plant()


def _api_root() -> Path | None:
    import os

    arms = Path(os.environ.get("VTBENCH_CACHE", Path.home() / ".cache" / "vtbench")) / "arms"
    roots = sorted(arms.glob("vtherm_api-*/src"))
    return roots[0] if roots else None


@pytest.mark.skipif(_api_root() is None, reason="no vtherm_api snapshot in the cache (receipts)")
def test_scheduler_replica_fires_cycle_start_callbacks_before_the_receipt(monkeypatch):
    from vtbench.simulation.vt_replica.cycle_scheduler import CycleScheduler

    monkeypatch.syspath_prepend(str(_api_root()))

    sim = _Sim()
    scheduler = CycleScheduler(sim, 10.0, "off")
    calls = []

    async def on_start(**kw):
        calls.append(("start", kw))

    async def on_receipt(receipt):
        calls.append(("receipt", receipt.applied_on_percent))

    scheduler.register_cycle_start_callback(on_start)
    scheduler.register_command_receipt_callback(on_receipt)
    scheduler.start_cycle("heat", 0.255, force=True)
    assert calls[0] == ("start", {"on_time_sec": 153, "off_time_sec": 447, "on_percent": 153 / 600,
                                  "hvac_mode": "heat"})
    assert calls[1] == ("receipt", 153 / 600)


def test_home_assistant_stand_ins_for_auto_tpi():
    from vtbench.simulation.ha_standins import SimConfig, SimConfigEntry, SimHass

    class _SimForHass:
        clock = _Clock()

    hass = SimHass(_SimForHass(), SimConfig())
    assert hass.config.units.temperature_unit == "°C"
    assert not Path(hass.config.path(".storage", "old.json")).exists()
    run_coroutine(hass.services.async_call("persistent_notification", "create", {"title": "t"}, blocking=False))
    assert hass.services.calls == [[0.0, "persistent_notification", "create", {"title": "t"}]]
    entry = SimConfigEntry(domain="versatile_thermostat", data={"a": 1, "b": 2}, entry_id="room")
    hass.config_entries.add(entry)
    assert hass.config_entries.async_update_entry(entry, data={"a": 1, "b": 3, "c": 4})
    assert not hass.config_entries.async_update_entry(entry, data={"a": 1, "b": 3, "c": 4})
    assert entry.data == {"a": 1, "b": 3, "c": 4}
    assert hass.config_entries.updates == [[0.0, "room", "data", {"b": 3, "c": 4}]]
