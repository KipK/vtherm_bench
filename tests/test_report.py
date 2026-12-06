"""Report: reduction of the channels, data files, manifest, rebuild from run folders, page smoke test with node."""

from __future__ import annotations

import glob
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from vtbench.description import load_description
from vtbench.report import (
    MANIFEST_GLOBAL, RUN_GLOBAL, STANDALONE_NAME, UPLOT_DIR, ReportBuilder, build_report, data_file_name,
    js_assignment, report_server, write_text_atomic,
)
from vtbench.report.channels import charts_for, value_unit
from vtbench.report.data import (
    bucket_edges, realised_power_percent, reduce_mean, reduce_minmax, rounded, run_chart_data, x_hours,
)

NODE = sorted(glob.glob(str(Path.home() / ".nvm/versions/node/v24*/bin/node")))
NODE = NODE[-1] if NODE else shutil.which("node")

BENCH = """\
name: report_demo
question: Does the variant do as well?
algorithm: smartpi
source: vtherm_smartpi
reference_arm: base
arms:
  base: {ref: main}
  variant: {ref: main, note: a variant}
duration_h: 2
seeds: [1, 2]
cells:
  room:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "07:00", c: 18.0}]}
metrics:
  settled: {function: settled_regulation, params: {from_h: 0}, note: regulation after the start}
rules:
  rms_no_worse: {kind: no_worse, value: settled.rms, tolerance: {absolute: 0.05}}
"""


def test_minmax_keeps_extremes_in_time_order_and_holds_empty_buckets():
    t = np.array([0.0, 10, 20, 30, 40, 50, 130, 140])
    v = np.array([1.0, 5, -2, 3, np.nan, 0, 7, 6])
    edges = np.array([0.0, 60, 120, 180])
    out = reduce_minmax(t, v, edges)
    # bucket 0: max 5 at t=10 then min -2 at t=20; bucket 1 empty: held at the last value (0); bucket 2: 7 then 6
    assert out.tolist() == [5.0, -2.0, 0.0, 0.0, 7.0, 6.0]
    assert np.isnan(reduce_minmax(t, v, edges, hold=False)[2])
    # every extreme of the raw series survives
    big_t = np.arange(10000.0)
    big_v = np.sin(big_t / 37.0) + (big_t == 4321) * 5.0 - (big_t == 777) * 4.0
    small = reduce_minmax(big_t, big_v, np.linspace(0, 10000, 51))
    assert np.nanmax(small) == big_v.max() and np.nanmin(small) == big_v.min()


def test_mean_is_time_weighted_on_the_held_step():
    t = np.array([0.0, 30.0])
    v = np.array([0.0, 1.0])               # 0 for 30 s, then 1
    out = reduce_mean(t, v, np.array([0.0, 60.0, 120.0]))
    assert out.tolist() == [0.5, 0.5, 1.0, 1.0]
    # before the first sample nothing is known
    assert np.isnan(reduce_mean(np.array([60.0]), np.array([2.0]), np.array([0.0, 60.0, 120.0]))[0])


def test_realised_power_and_axis():
    grid_t = np.arange(0.0, 7201.0, 60.0)
    energy = grid_t * 750.0                  # 750 W all along on a 1500 W heater
    edges = bucket_edges(7200.0, grid_t, 4)
    assert np.allclose(realised_power_percent(grid_t, energy, edges, 1500.0), 50.0)
    assert x_hours(edges)[:2] == [0.125, 0.375]
    assert len(bucket_edges(600.0, np.arange(0.0, 601.0, 60.0), 600)) == 11      # at most one bucket per grid step


def test_rounding_and_file_names():
    assert rounded(np.array([0.000123456789, 20.0, np.nan, -0.0, 1234.5678]), 4) == [0.0001235, 20, None, 0, 1235]
    assert data_file_name("arm_a", "cell_b", 7) == "arm_a__cell_b__seed_7.js"
    assert value_unit("comfort_grid_b", "lateness_min") == "min"
    assert value_unit("anything", "stage_end_h") == "h"


def test_atomic_write_leaves_no_temporary_file(tmp_path):
    path = tmp_path / "data" / "manifest.js"
    write_text_atomic(path, "a")
    write_text_atomic(path, js_assignment(MANIFEST_GLOBAL, {"x": float("nan")}))
    assert path.read_text() == "window.VTBENCH_MANIFEST = {\"x\":null};\n"
    assert [p.name for p in path.parent.iterdir()] == ["manifest.js"]


def test_vendored_uplot_matches_its_recorded_hashes():
    text = (UPLOT_DIR / "SOURCE.txt").read_text()
    for name in ("uPlot.iife.min.js", "uPlot.min.css", "LICENSE"):
        digest = hashlib.sha256((UPLOT_DIR / name).read_bytes()).hexdigest()
        assert re.search(rf"{re.escape(name)}\s+sha256 {digest}", text), name


def _fake_run(folder: Path, arm: str, seed: int, *, rms: float) -> None:
    """A run folder as the worker writes it (2 h, a few calculations)."""
    folder.mkdir(parents=True)
    grid_t = np.arange(0.0, 7201.0, 60.0)
    calc = np.array([[t, 20.0, 0.3 + 0.1 * (t > 3600), 0.03, 0.0005] for t in np.arange(0.0, 7200.0, 30.0)])
    np.savez_compressed(folder / "trace.npz", grid_t=grid_t, grid_air=19.5 + 0.0001 * grid_t,
                        grid_setpoint=np.where(grid_t < 3600, 20.0, 18.0), grid_energy_j=grid_t * 450.0,
                        calc=calc, calc_fields=np.asarray(("t", "air", "on_percent", "a", "b")))
    record = {"run": f"{arm}/room/seed_{seed}", "arm": arm, "cell": "room", "seed": seed, "freeze_id": "f1",
              "spec": {"duration_s": 7200.0, "room": {"heater_power_w": 1500.0}},
              "truth": {"a": 0.037, "b": 0.00047}, "n_calc": len(calc), "wall_s": 1.5, "cpu_s": 1.4}
    (folder / "record.json").write_text(json.dumps(record))
    (folder / "metrics.json").write_text(json.dumps({"evaluation_id": "e1", "metrics": {"settled": {
        "rms": rms, "n_windows": 3, "not_a_number": [1, 2]}}}))


def test_rebuild_from_run_folders_and_page_smoke(tmp_path):
    folder = tmp_path / "bench"
    folder.mkdir()
    (folder / "bench.yaml").write_text(BENCH)
    description = load_description(folder)
    lot = tmp_path / "lot"
    _fake_run(lot / "base/room/seed_1", "base", 1, rms=0.10)
    _fake_run(lot / "base/room/seed_2", "base", 2, rms=0.12)
    _fake_run(lot / "variant/room/seed_1", "variant", 1, rms=0.30)
    (lot / "variant/room/seed_2").mkdir(parents=True)
    (lot / "variant/room/seed_2/error.json").write_text(json.dumps({"error": "Traceback\nValueError: boom"}))
    progress = [{"at": "2026-12-06T10:00:00+01:00", "event": "start", "runs": 4, "skipped": 0, "jobs": 2},
                {"at": "2026-12-06T10:00:01+01:00", "event": "run_start", "run": "base/room/seed_1", "worker": 1},
                {"at": "2026-12-06T10:00:03+01:00", "event": "run_done", "run": "base/room/seed_1", "total_s": 2.0,
                 "peak_rss_mb": 321.5},
                {"at": "2026-12-06T10:00:09+01:00", "event": "end", "done": 3, "failed": 1, "wall_s": 9.0}]
    (lot / "progress.jsonl").write_text("".join(json.dumps(e) + "\n" for e in progress))
    builder = ReportBuilder(description, lot, folder / "report", source="lot", keys=description.run_keys(),
                            seeds=[1, 2], cells=["room"], duration_h=2, freeze={"freeze_id": "f1",
                                                                                 "evaluation_id": "e1"})
    page = build_report(builder)
    assert page.is_file() and (folder / "report/assets/uPlot.iife.min.js").is_file()
    m = builder.manifest()
    assert m["progress"]["state"] == "finished" and m["progress"]["counts"] == {
        "done": 3, "failed": 1, "running": 0, "pending": 0, "interrupted": 0}
    runs = {r["id"]: r for r in m["runs"]}
    assert runs["variant/room/seed_2"]["error"] == "ValueError: boom"
    assert runs["base/room/seed_1"]["peak_rss_mb"] == 321.5
    assert runs["base/room/seed_1"]["metrics"] == {"settled": {"rms": 0.10, "n_windows": 3}}
    rule = m["provisional_rules"]["variant"]["rms_no_worse"]
    assert rule["status"] == "FAIL" and rule["rows"][0]["variant"] == 0.30
    assert m["bench"]["metrics"][0]["note"] == "regulation after the start"
    assert m["evaluation"] is None
    data_path = folder / "report/data" / data_file_name("base", "room", 1)
    text = data_path.read_text()
    assert text.startswith(f"window.{RUN_GLOBAL} = window.{RUN_GLOBAL} || {{}};")
    assert data_path.stat().st_size < 60_000
    # the run data as the page reads it: same buckets for every run, extremes of the room air kept
    data = run_chart_data(json.loads((lot / "base/room/seed_1/record.json").read_text()),
                          dict(np.load(lot / "base/room/seed_1/trace.npz")), charts_for("smartpi"))
    assert data["buckets"] == 120 and data["references"]["truth.b"] == 0.00047
    assert data["series"]["grid.air"][0] == 19.5 and max(data["series"]["grid.air"]) == pytest.approx(20.22, 1e-3)
    assert data["series"]["heater.realised"][0] == pytest.approx(30.0)
    assert data["series"]["calc.on_percent"][-1] == pytest.approx(40.0)
    if NODE is None:
        pytest.skip("node is not installed")
    script = (
        "global.window = {};\n"
        f"require({json.dumps(str(folder / 'report/data/manifest.js'))});\n"
        f"require({json.dumps(str(data_path))});\n"
        "const m = window.VTBENCH_MANIFEST, d = window.VTBENCH_RUN_DATA['base/room/seed_1'];\n"
        "if (m.runs.length !== 4 || d.series['grid.air'].length !== 2 * d.buckets) process.exit(3);\n"
        f"new Function(require('fs').readFileSync({json.dumps(str(folder / 'report/assets/report.js'))}, 'utf8'));\n"
        "console.log('ok');\n")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def _built_report(tmp_path, question: str = "Does the variant do as well?") -> tuple[Path, ReportBuilder]:
    folder = tmp_path / "bench"
    folder.mkdir()
    (folder / "bench.yaml").write_text(BENCH.replace("Does the variant do as well?", json.dumps(question)))
    description = load_description(folder)
    lot = tmp_path / "lot"
    _fake_run(lot / "base/room/seed_1", "base", 1, rms=0.10)
    _fake_run(lot / "variant/room/seed_1", "variant", 1, rms=0.30)
    builder = ReportBuilder(description, lot, folder / "report", source="lot", keys=description.run_keys(),
                            seeds=[1, 2], cells=["room"], duration_h=2, freeze={"freeze_id": "f1",
                                                                                 "evaluation_id": "e1"})
    build_report(builder)
    return folder / "report", builder


def test_self_contained_report_loads_nothing_and_holds_every_run(tmp_path):
    # a data value holding a closing script tag cannot end its script element
    report_dir, builder = _built_report(tmp_path, question="is </script> harmless?")
    html = (report_dir / STANDALONE_NAME).read_text(encoding="utf-8")
    # no relative file: every asset and data file is inline
    assert not re.search(r"""(src|href)\s*=\s*["'](?!#)""", html)
    scripts = re.findall(r"<script>\n(.*?)</script>", html, flags=re.S)
    assert len(scripts) == 3                      # uPlot, data, page code
    assert "Copyright" in html                    # uPlot's licence travels with its code
    data = scripts[1]
    assert data.startswith("window.VTBENCH_EMBEDDED = true;")
    assert data.count(f"window.{RUN_GLOBAL}[") == 2
    assert "is <\\/script> harmless?" in html
    if NODE is None:
        pytest.skip("node is not installed")
    data = re.findall(r"<script>\n(.*?)</script>", html, flags=re.S)[1]
    script = ("global.window = {};\n" + data + "\n"
              "const m = window.VTBENCH_MANIFEST;\n"
              "if (!window.VTBENCH_EMBEDDED || m.bench.question !== 'is </script> harmless?') process.exit(3);\n"
              "if (Object.keys(window.VTBENCH_RUN_DATA).sort().join() !== 'base/room/seed_1,variant/room/seed_1')"
              " process.exit(4);\n"
              "console.log('ok');\n")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr


def test_serve_gives_the_report_folder_without_cache(tmp_path):
    import threading
    import urllib.request

    report_dir, _ = _built_report(tmp_path)
    server = report_server(report_dir, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}/"
        with urllib.request.urlopen(base + "data/manifest.js", timeout=10) as reply:
            assert reply.headers["Cache-Control"] == "no-store"
            assert reply.read().startswith(b"window.VTBENCH_MANIFEST = ")
        with urllib.request.urlopen(base, timeout=10) as reply:
            assert b"assets/report.js" in reply.read()
    finally:
        server.shutdown()
        server.server_close()
