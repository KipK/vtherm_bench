"""HTML report of a lot or a pilot: a static page that follows the lot while it runs.

Layout of the report folder (``<bench>/report/`` for the lot, ``<bench>/report_pilot/`` for the pilot)::

    index.html                       the page (opens over file://, no server)
    assets/                          report.js, report.css, uPlot (vendored, MIT)
    data/manifest.js                 window.VTBENCH_MANIFEST = {...}: bench, runs and their state, metric values,
                                     progress, provisional rule table, final evaluation when present
    data/<arm>__<cell>__seed_<n>.js  chart data of one finished run (window.VTBENCH_RUN_DATA[...] = {...})
    report.html                      the same page in one self-contained file: CSS, uPlot, page code, manifest and
                                     every run's data inline (for viewers that cannot load relative files, such as
                                     an editor preview writing the HTML text into a frame); a snapshot, rewritten
                                     with the manifest

Python writes data only; the page draws the charts. Data files are ``.js`` scripts assigning to a global, because a
page opened from the disk cannot ``fetch`` local JSON. Every file is written atomically (temporary file, rename), so
the page never reads half a file. During a lot the orchestrator calls :meth:`ReportBuilder.on_event` after each
progress event: a finished run writes its data file, then the manifest is rewritten; the page reloads the manifest
on a timer while the lot runs (``report.html`` is rewritten at the same time). ``vtbench report`` rebuilds the same folder from the run folders and
``progress.jsonl`` (no simulation).

The provisional rule table uses the evaluator's own rule code (``evaluation.rules``) on the metric values of the runs
done so far; validity, precondition and bench tables need the whole lot and come only from ``vtbench eval``
(``results/eval.json``, shown when it belongs to the same freeze).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from ..description import BenchDescription
from .channels import charts_for, value_unit
from .data import DEFAULT_BUCKETS, run_chart_data

PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
UPLOT_DIR = PACKAGE_DIR / "vendor" / "uplot"
UPLOT_FILES = ("uPlot.iife.min.js", "uPlot.min.css", "LICENSE")
STATIC_FILES = ("report.js", "report.css")
LOT_REPORT, PILOT_REPORT = "report", "report_pilot"
MANIFEST_NAME = "manifest.js"
STANDALONE_NAME = "report.html"
MANIFEST_GLOBAL, RUN_GLOBAL = "VTBENCH_MANIFEST", "VTBENCH_RUN_DATA"
RECORD_FILE, TRACE_FILE, METRICS_FILE, ERROR_FILE = "record.json", "trace.npz", "metrics.json", "error.json"
PROGRESS_FILE = "progress.jsonl"


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_time(text: str | None) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def data_file_name(arm: str, cell: str, seed: int) -> str:
    return f"{arm}__{cell}__seed_{seed}.js"


def _json(data: Any) -> str:
    def default(value: Any):
        if isinstance(value, (np.floating, np.integer, np.bool_)):
            return value.item()
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, (tuple, set)):
            return list(value)
        if isinstance(value, Path):
            return str(value)
        raise TypeError(f"not serialisable: {type(value).__name__}")

    return json.dumps(_finite(data), default=default, separators=(",", ":"), ensure_ascii=False)


def _finite(data: Any) -> Any:
    """NaN and infinities become None (JSON has no NaN)."""
    if isinstance(data, float):
        return data if np.isfinite(data) else None
    if isinstance(data, dict):
        return {k: _finite(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_finite(v) for v in data]
    return data


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def js_assignment(global_name: str, data: Any, key: str | None = None) -> str:
    """A script assigning ``data`` to ``window.<global_name>`` (or to its entry ``key``)."""
    if key is None:
        return f"window.{global_name} = {_json(data)};\n"
    return (f"window.{global_name} = window.{global_name} || {{}};\n"
            f"window.{global_name}[{json.dumps(key)}] = {_json(data)};\n")


def _scalar(v: Any) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))


def _setpoint_text(setpoint: dict) -> str:
    daily = setpoint.get("daily") or []
    return ", ".join(f"{p.get('at')} {p.get('c')} °C" for p in daily) or json.dumps(setpoint)


def _outdoor_text(outdoor: dict) -> str:
    if "constant_c" in outdoor:
        return f"constant {outdoor['constant_c']} °C"
    if "steps" in outdoor:
        return ", ".join(f"from {x['from_h']:g} h {x['c']:g} °C" for x in outdoor["steps"])
    return json.dumps(outdoor)


class ReportBuilder:
    """State of a report folder: the runs of a lot (or pilot), their progress and their data files."""

    def __init__(self, description: BenchDescription, runs_dir: Path, out_dir: Path, *, source: str,
                 keys: list[tuple[str, str, int]], seeds: list[int], cells: list[str], duration_h: float | None,
                 freeze: dict | None = None, buckets: int = DEFAULT_BUCKETS) -> None:
        from ..evaluation.spec import parse_evaluation

        self.description = description
        self.runs_dir = Path(runs_dir)
        self.out_dir = Path(out_dir)
        self.source = source
        self.keys = list(keys)
        self.seeds = list(seeds)
        self.cells = list(cells)
        self.duration_h = duration_h
        self.freeze = freeze
        self.buckets = buckets
        self.spec = parse_evaluation(description)
        self.charts = charts_for(description.algorithm)
        self.runs: dict[str, dict] = {}
        self._data_text: dict[str, str] = {}      # data file name -> script text written in this session
        for arm, cell, seed in self.keys:
            rid = f"{arm}/{cell}/seed_{seed}"
            self.runs[rid] = {"id": rid, "arm": arm, "cell": cell, "seed": seed, "status": "pending",
                              "data": None, "metrics": None}
        self.progress: dict[str, Any] = {"state": "not started", "started_at": None, "finished_at": None,
                                         "jobs": None, "stopped": None, "skipped": 0}

    # -- files -----------------------------------------------------------------------------------------------------
    def install(self) -> None:
        """Copy the page and its assets (always: a newer tool brings a newer page)."""
        assets = self.out_dir / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        (self.out_dir / "data").mkdir(parents=True, exist_ok=True)
        for name in STATIC_FILES:
            shutil.copyfile(STATIC_DIR / name, assets / name)
        for name in UPLOT_FILES:
            target = assets / (f"uPlot.{name}" if name == "LICENSE" else name)
            shutil.copyfile(UPLOT_DIR / name, target)
        shutil.copyfile(STATIC_DIR / "index.html", self.out_dir / "index.html")

    def _run_folder(self, run: dict) -> Path:
        return self.runs_dir / run["arm"] / run["cell"] / f"seed_{run['seed']}"

    def refresh_run(self, rid: str, *, force: bool = True) -> None:
        """Read a run folder: a finished run gets its data file (rewritten unless ``force`` is false and it is newer
        than the record) and its metric values; a failed run its error."""
        run = self.runs[rid]
        folder = self._run_folder(run)
        record_path, trace_path = folder / RECORD_FILE, folder / TRACE_FILE
        if (folder / ERROR_FILE).is_file():
            try:
                error = json.loads((folder / ERROR_FILE).read_text(encoding="utf-8")).get("error", "")
            except (OSError, ValueError):
                error = "error.json unreadable"
            run.update(status="failed", error=str(error).strip().splitlines()[-1][:300] if error else "")
            return
        if not (record_path.is_file() and trace_path.is_file()):
            return
        record = json.loads(record_path.read_text(encoding="utf-8"))
        # a run folder of the old layout may hold a record of another freeze; a link points to the run store, keyed
        # by the run's inputs (a run made by the lot of another freeze with the same inputs belongs to this one)
        if (self.freeze is not None and not folder.is_symlink()
                and record.get("freeze_id") != self.freeze.get("freeze_id")):
            return
        name = data_file_name(run["arm"], run["cell"], run["seed"])
        target = self.out_dir / "data" / name
        if force or not target.is_file() or target.stat().st_mtime < record_path.stat().st_mtime:
            with np.load(trace_path) as npz:
                arrays = {k: npz[k] for k in npz.files}
            # the bench's reference values of the cell (references.json) as record paths ``bench_references.*``
            record = {**record, "bench_references": self.spec.references.get(run["cell"], {})}
            data = run_chart_data(record, arrays, self.charts, buckets=self.buckets)
            text = js_assignment(RUN_GLOBAL, data, key=rid)
            write_text_atomic(target, text)
            self._data_text[name] = text
        metrics, metrics_eval = None, None
        if (folder / METRICS_FILE).is_file():
            try:
                stored = json.loads((folder / METRICS_FILE).read_text(encoding="utf-8"))
                metrics = {inst: {k: v for k, v in values.items() if _scalar(v)}
                           for inst, values in (stored.get("metrics") or {}).items()}
                metrics_eval = stored.get("evaluation_id")
            except (OSError, ValueError):
                metrics = None
        run.update(status="done", data=name, metrics=metrics, metrics_evaluation_id=metrics_eval,
                   n_calc=record.get("n_calc"), sim_wall_s=record.get("wall_s"), cpu_s=record.get("cpu_s"),
                   error=None)

    def scan(self, *, force: bool = True) -> None:
        for rid in self.runs:
            self.refresh_run(rid, force=force)

    # -- progress --------------------------------------------------------------------------------------------------
    def on_event(self, event: str, entry: dict, *, write: bool = True) -> None:
        """Progress event of the runner (same fields as ``progress.jsonl``)."""
        at = entry.get("at")
        p = self.progress
        rid = entry.get("run")
        run = self.runs.get(rid) if rid else None
        if event == "start":
            p.update(state="running", started_at=at, finished_at=None, jobs=entry.get("jobs"), stopped=None,
                     skipped=entry.get("skipped", 0), session_done=0, session_run_s=[])
            for r in self.runs.values():
                if r["status"] in ("running", "interrupted"):
                    r["status"] = "pending"
        elif event == "run_start" and run is not None:
            run.update(status="running", since=at, worker=entry.get("worker"))
        elif event == "run_done" and run is not None:
            run.update(total_s=entry.get("total_s"), peak_rss_mb=entry.get("peak_rss_mb"), since=None)
            if entry.get("total_s") is not None:
                p.setdefault("session_run_s", []).append(float(entry["total_s"]))
            if write:
                self.refresh_run(rid)
            else:
                run["status"] = "done"
        elif event == "run_failed" and run is not None:
            run.update(status="failed", error=str(entry.get("error", ""))[:300], since=None)
        elif event == "run_interrupted" and run is not None:
            run.update(status="interrupted", since=None)
        elif event == "memory_low":
            p["stopped"] = f"available memory {entry.get('available_mb')} MB under the floor of " \
                           f"{entry.get('min_free_mb')} MB"
        elif event == "end":
            p.update(state="stopped" if (entry.get("stopped") or p.get("stopped")) else "finished", finished_at=at,
                     wall_s=entry.get("wall_s"))
            for r in self.runs.values():
                if r["status"] == "running":
                    r["status"] = "interrupted"
        else:
            return
        p["updated_at"] = at
        if write:
            self.write_manifest()

    def replay_progress(self) -> None:
        """Replay ``progress.jsonl`` without writing anything: every session, so that the runs of an earlier session
        keep their times and memory; the progress block describes the last session (each ``start`` resets it)."""
        path = self.runs_dir / PROGRESS_FILE
        if not path.is_file():
            return
        entries = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
        for entry in entries:
            self.on_event(entry.get("event", ""), entry, write=False)
        if self.progress["state"] == "running":
            self.progress["state"] = "running or interrupted"     # no end event: still running, or killed

    def _progress_summary(self) -> dict:
        p = dict(self.progress)
        counts = {s: 0 for s in ("done", "failed", "running", "pending", "interrupted")}
        for r in self.runs.values():
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        p["counts"] = counts
        p["total"] = len(self.runs)
        times = p.pop("session_run_s", None) or [r["total_s"] for r in self.runs.values() if r.get("total_s")]
        p.pop("session_done", None)
        mean = float(np.mean(times)) if times else None
        p["mean_run_s"] = None if mean is None else round(mean, 1)
        p["estimate_remaining_s"] = None
        if mean is not None and p.get("state") == "running":
            now = _dt.datetime.now().astimezone()
            left = counts["pending"] * mean
            for r in self.runs.values():
                if r["status"] == "running":
                    since = _parse_time(r.get("since"))
                    left += max(0.0, mean - ((now - since).total_seconds() if since else 0.0))
            p["estimate_remaining_s"] = round(left / max(1, int(p.get("jobs") or 1)), 0)
        return p

    # -- manifest --------------------------------------------------------------------------------------------------
    def _bench_summary(self) -> dict:
        d = self.description
        ref = d.reference_arm
        arms = []
        for name, arm in d.arms.items():
            arms.append({"name": name, "reference": name == ref, "ref": arm.ref,
                         "patch": arm.patch.name if arm.patch else None, "options": arm.options or None,
                         "note": arm.note})
        judged = set(self.spec.judged_cells(d))
        cells = []
        for name in self.cells:
            c = d.cells[name]
            cells.append({"name": name, "plant": c.plant, "emitter": c.emitter, "sensor": c.sensor,
                          "actuator": c.actuator, "outdoor": _outdoor_text(c.outdoor),
                          "setpoint": _setpoint_text(c.setpoint), "mode": c.mode, "judged": name in judged,
                          "options": c.options or None, "note": c.note,
                          "events": [f"{t:g} h: {s}" + (f" {json.dumps(data)}" if data else "")
                                     + (f" (arms {', '.join(arms)})" if arms else "")
                                     for t, s, data, arms in (c.events or ())]
                          + [f"{t:g} h: plant change {json.dumps(factors)}"
                             for t, factors in (c.plant_changes or ())]})
        metric_notes = {k: (v or {}).get("note", "") for k, v in (d.data.get("metrics") or {}).items()}
        metrics = [{"name": m.name, "function": m.function, "note": metric_notes.get(m.name, "")}
                   for m in self.spec.metrics.values()]
        rules = [{"name": r.name, "kind": r.kind, "role": r.role, "values": list(r.values), "note": r.note,
                  "direction": r.direction, "members": list(r.rules)} for r in self.spec.rules.values()]
        return {"name": d.name, "question": d.question.strip(), "algorithm": d.algorithm, "handler": d.handler,
                "reference_arm": ref, "arms": arms, "cells": cells, "seeds": self.seeds,
                "duration_h": self.duration_h, "metrics": metrics, "rules": rules}

    def _value_units(self) -> dict:
        units = {}
        for m in self.spec.metrics.values():
            for run in self.runs.values():
                for value in (run.get("metrics") or {}).get(m.name, {}):
                    units[f"{m.name}.{value}"] = value_unit(m.function, value)
        return units

    def _provisional_rules(self) -> dict:
        from ..evaluation.rules import GroupValues, evaluate_rules

        done = [SimpleNamespace(arm=r["arm"], cell=r["cell"], seed=r["seed"], metrics=r["metrics"])
                for r in self.runs.values() if r["status"] == "done" and r.get("metrics") is not None]
        ref = self.description.reference_arm
        judged = [c for c in self.spec.judged_cells(self.description) if c in self.cells]
        if not done or not self.spec.rules or not judged:
            return {}
        gv = GroupValues(done, self.seeds)
        out = {}
        for variant in self.description.arms:
            if variant == ref or not any(r.arm == variant for r in done):
                continue
            out[variant] = evaluate_rules(self.spec, gv, judged, ref, variant)
        return out

    def _final_evaluation(self) -> dict | None:
        if self.source != "lot" or self.freeze is None:
            return None
        path = self.description.folder / "results" / "eval.json"
        if not path.is_file():
            return None
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if result.get("freeze_id") != self.freeze.get("freeze_id"):
            return {"stale": True, "freeze_id": result.get("freeze_id")}
        return {k: result.get(k) for k in ("freeze_id", "evaluation_id", "freeze_checked", "verdicts", "rules",
                                           "judged_cells", "reported_cells")} | {
            "validity": {k: (result.get("validity") or {}).get(k) for k in ("status", "issues", "issue_count")},
            "precondition": {"status": (result.get("precondition") or {}).get("status"),
                             "items": [{k: v for k, v in i.items() if k in ("kind", "value", "table", "check", "ok",
                                                                            "note", "at_most", "at_least")}
                                       for i in (result.get("precondition") or {}).get("items", [])]},
            "modified": _dt.datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")}

    def manifest(self) -> dict:
        freeze = self.freeze or {}
        runs = []
        for r in self.runs.values():
            runs.append({k: r.get(k) for k in ("id", "arm", "cell", "seed", "status", "data", "metrics", "since",
                                               "total_s", "sim_wall_s", "cpu_s", "n_calc", "peak_rss_mb", "error",
                                               "metrics_evaluation_id")})
        return {
            "format": 1,
            "generated_at": _now(),
            "source": self.source,
            "runs_dir": str(self.runs_dir),
            "freeze_id": freeze.get("freeze_id"),
            "evaluation_id": freeze.get("evaluation_id"),
            "bench": self._bench_summary(),
            "charts": self.charts,
            "value_units": self._value_units(),
            "progress": self._progress_summary(),
            "runs": runs,
            "provisional_rules": self._provisional_rules(),
            "evaluation": self._final_evaluation(),
        }

    def write_manifest(self) -> Path:
        """Write ``data/manifest.js``, then the self-contained ``report.html`` with the same manifest."""
        path = self.out_dir / "data" / MANIFEST_NAME
        manifest_text = js_assignment(MANIFEST_GLOBAL, self.manifest())
        write_text_atomic(path, manifest_text)
        self.write_standalone(manifest_text)
        return path

    def _run_data_text(self, name: str) -> str | None:
        text = self._data_text.get(name)
        if text is None:
            try:
                text = (self.out_dir / "data" / name).read_text(encoding="utf-8")
            except OSError:
                return None
            self._data_text[name] = text
        return text

    def write_standalone(self, manifest_text: str) -> Path:
        """``report.html``: the page with its CSS, uPlot, page code, the manifest and the data of every finished run
        inline, so that it renders from its text alone (no relative file is loaded)."""
        data = [self._run_data_text(r["data"]) for r in self.runs.values() if r["status"] == "done" and r["data"]]
        scripts = ["window.VTBENCH_EMBEDDED = true;\n", manifest_text] + [t for t in data if t is not None]
        html = standalone_html("".join(scripts))
        path = self.out_dir / STANDALONE_NAME
        write_text_atomic(path, html)
        return path


def _inline_script(text: str) -> str:
    # ``</script`` or ``<!--`` inside a script element would end or alter it; ``<\/`` and ``<\!`` mean the same in
    # the JavaScript strings where they can appear (JSON data, minified code).
    text = re.sub(r"</(script)", r"<\\/\1", text, flags=re.IGNORECASE).replace("<!--", "<\\!--")
    return f"<script>\n{text}</script>"


def standalone_html(data_scripts: str) -> str:
    """The page of ``static/index.html`` with every asset inline and ``data_scripts`` before the page code."""
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    replacements = {
        '<link rel="stylesheet" href="assets/uPlot.min.css">':
            "<style>\n" + (UPLOT_DIR / "uPlot.min.css").read_text(encoding="utf-8") + "</style>",
        '<link rel="stylesheet" href="assets/report.css">':
            "<style>\n" + (STATIC_DIR / "report.css").read_text(encoding="utf-8") + "</style>",
        '<script src="assets/uPlot.iife.min.js"></script>':
            "<!-- uPlot 1.6.32 (vendored), its licence:\n" + (UPLOT_DIR / "LICENSE").read_text(encoding="utf-8")
            + "-->\n"
            + _inline_script((UPLOT_DIR / "uPlot.iife.min.js").read_text(encoding="utf-8")),
        '<script src="assets/report.js"></script>':
            _inline_script(data_scripts) + "\n"
            + _inline_script((STATIC_DIR / "report.js").read_text(encoding="utf-8")),
    }
    for old, new in replacements.items():
        if page.count(old) != 1:
            raise ValueError(f"report page template: {old!r} not found once")
        page = page.replace(old, new)
    return page


def lot_report(description: BenchDescription, runs_dir: Path, freeze: dict | None, *,
               out_dir: Path | None = None) -> ReportBuilder:
    return ReportBuilder(description, runs_dir, out_dir or description.folder / LOT_REPORT, source="lot",
                         keys=description.run_keys(), seeds=list(description.seeds), cells=list(description.cells),
                         duration_h=description.duration_h, freeze=freeze)


def pilot_report(description: BenchDescription, runs_dir: Path, *, out_dir: Path | None = None) -> ReportBuilder:
    p = description.pilot
    keys = [(a, c, s) for a in p.arms for s in p.seeds for c in p.cells]
    return ReportBuilder(description, runs_dir, out_dir or description.folder / PILOT_REPORT, source="pilot",
                         keys=keys, seeds=list(p.seeds), cells=list(p.cells),
                         duration_h=p.duration_h or description.duration_h)


def build_report(builder: ReportBuilder) -> Path:
    """Rebuild a report folder from the run folders and ``progress.jsonl``; return the page path."""
    builder.install()
    builder.replay_progress()
    builder.scan(force=True)
    builder.write_manifest()
    return builder.out_dir / "index.html"


def report_server(folder: Path, *, port: int, host: str = "127.0.0.1"):
    """An HTTP server (standard library) on a report folder; port 0 picks a free port."""
    import functools
    import http.server

    class Handler(http.server.SimpleHTTPRequestHandler):
        def end_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")     # the data files change while a lot runs
            super().end_headers()

        def log_message(self, format: str, *args) -> None:  # noqa: A002  quiet: one line per request is noise
            pass

    return http.server.ThreadingHTTPServer((host, port), functools.partial(Handler, directory=str(folder)))


def serve_report(folder: Path, *, port: int, host: str = "127.0.0.1", report=print) -> int:
    """Serve a report folder over HTTP in the foreground until interrupted. The multi-file page then loads its data
    by URL and reloads it while a lot runs, in any browser (an editor's built-in browser, or a host browser through a
    forwarded port). Nothing is rebuilt: the lot, ``pilot`` or ``vtbench report`` write the folder. Exit code 0 on
    interruption, 2 when the folder holds no page."""
    folder = Path(folder)
    if not (folder / "index.html").is_file():
        report(f"error: no report page in {folder}: run the lot, the pilot or vtbench report first")
        return 2
    server = report_server(folder, port=port, host=host)
    report(f"serving {folder} on http://{host}:{server.server_address[1]}/ (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    report("stopped")
    return 0
