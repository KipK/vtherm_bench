"""Lot runner: persistent worker processes, one arm per worker, longest runs first, resume, progress log.

The orchestrator runs in the foreground and never detaches anything: it starts at most ``jobs`` worker processes
(``vtbench.runner.worker``), each bound to one arm (its imports are paid once), hands them runs one at a time and
waits on their answers (blocking reads, no polling). When a worker has no run of its arm left it stops, and a worker
for the arm with the most runs waiting takes its place. A run whose ``record.json`` holds the current freeze id is
skipped (resume). A failed run is recorded (``error.json``) and the lot goes on; a worker that dies is replaced.
Progress: one JSON line per event in ``progress.jsonl`` of the output folder (append only) and a line on stdout.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..arms import BenchTrees
from ..config import MachineConfig
from ..description import BenchDescription
from ..evaluation.lot import ERROR_FILE, RECORD_FILE, TRACE_FILE, run_dir, write_json_atomic

DEFAULT_JOBS = 3
THREAD_ENV = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
PROGRESS_FILE = "progress.jsonl"


@dataclass(frozen=True)
class RunKey:
    arm: str
    cell: str
    seed: int
    hours: float

    @property
    def run_id(self) -> str:
        return f"{self.arm}/{self.cell}/seed_{self.seed}"


@dataclass
class RunSetResult:
    done: list[str] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    wall_s: float = 0.0


def _now() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def is_done(out: Path, freeze_id: str | None) -> bool:
    """A run is done when its trace and record exist, the record was made under ``freeze_id`` and no error was
    recorded after it (a run whose metrics failed is not done)."""
    record = out / RECORD_FILE
    if freeze_id is None or not record.is_file() or not (out / TRACE_FILE).is_file() or (out / ERROR_FILE).exists():
        return False
    try:
        return json.loads(record.read_text(encoding="utf-8")).get("freeze_id") == freeze_id
    except (OSError, ValueError):
        return False


class _Worker:
    def __init__(self, index: int, arm: str, init: dict, log_dir: Path, events: "queue.Queue") -> None:
        self.index, self.arm = index, arm
        self.current: RunKey | None = None
        env = {**os.environ, **THREAD_ENV}
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log = open(log_dir / f"worker_{index}_{arm}.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "-m", "vtbench.runner.worker", json.dumps(init)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, env=env,
                                     text=True, bufsize=1)
        self.thread = threading.Thread(target=self._read, args=(events,), daemon=True)
        self.thread.start()

    def _read(self, events: "queue.Queue") -> None:
        for line in self.proc.stdout:
            try:
                events.put((self, json.loads(line)))
            except ValueError:
                continue
        self.proc.wait()
        events.put((self, {"event": "exit", "code": self.proc.returncode}))

    def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def stop(self) -> None:
        try:
            self.send({"cmd": "stop"})
            self.proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass


def run_set(description: BenchDescription, trees: BenchTrees, config: MachineConfig, keys: list[RunKey],
            out_root: Path, *, freeze_id: str | None, evaluation_id: str | None, jobs: int = DEFAULT_JOBS,
            resume: bool = True, report=print) -> RunSetResult:
    """Run ``keys`` into ``out_root/<arm>/<cell>/seed_<n>``; return what was done, failed and skipped."""
    from ..algorithms import get_adapter

    adapter = get_adapter(description.algorithm)
    packages = adapter.dependency_packages()
    out_root.mkdir(parents=True, exist_ok=True)
    progress = open(out_root / PROGRESS_FILE, "a", encoding="utf-8")
    result = RunSetResult()

    def log(event: str, **data) -> None:
        progress.write(json.dumps({"at": _now(), "event": event, **data}) + "\n")
        progress.flush()

    pending: dict[str, list[RunKey]] = {}
    for key in keys:
        if resume and is_done(run_dir(out_root, key.arm, key.cell, key.seed), freeze_id):
            result.skipped.append(key.run_id)
            continue
        pending.setdefault(key.arm, []).append(key)
    for arm in pending:                       # longest first, canonical order otherwise (stable sort)
        pending[arm].sort(key=lambda k: -k.hours)
    total = sum(len(v) for v in pending.values())
    log("start", runs=total, skipped=len(result.skipped), jobs=jobs, freeze_id=freeze_id)
    report(f"{total} runs to do, {len(result.skipped)} already done; up to {jobs} workers")
    if total == 0:
        log("end", done=0, failed=0, wall_s=0.0)
        progress.close()
        return result

    def init_for(arm: str) -> dict:
        owners = {adapter.import_check.arm_package: str(trees.arms[arm].root.resolve())}
        for dep_name, root in trees.dependency_import_roots.items():
            if dep_name in packages:
                owners[packages[dep_name]] = str(root.resolve())
        return {"bench": str(description.path), "arm": arm, "sys_path": [str(p) for p in trees.sys_path_for(arm)],
                "owners": owners, "arm_snapshot": {"key": trees.arms[arm].key, "root": str(trees.arms[arm].root)},
                "freeze_id": freeze_id, "evaluation_id": evaluation_id}

    events: queue.Queue = queue.Queue()
    workers: list[_Worker] = []
    counter = [0]
    t0 = time.perf_counter()
    finished = 0

    def waiting(arm: str) -> int:
        return len(pending.get(arm, []))

    def spawn_for_best_arm() -> bool:
        """Start a worker for the arm with the most waiting runs per worker, if one has runs no worker will take
        soon (more waiting runs than its workers still starting); return whether one was started."""
        def workers_of(arm: str) -> int:
            return sum(1 for w in workers if w.arm == arm)

        def starting(arm: str) -> int:
            return sum(1 for w in workers if w.arm == arm and w.current is None)

        candidates = [a for a in pending if waiting(a) > starting(a)]
        if not candidates or len(workers) >= jobs:
            return False
        arm = max(candidates, key=lambda a: waiting(a) / (workers_of(a) + 1))
        counter[0] += 1
        workers.append(_Worker(counter[0], arm, init_for(arm), out_root / "logs", events))
        log("worker_start", worker=counter[0], arm=arm)
        return True

    def assign(worker: _Worker) -> None:
        queue_ = pending.get(worker.arm) or []
        if not queue_:
            worker.current = None
            worker.stop()
            return
        key = queue_.pop(0)
        worker.current = key
        out = run_dir(out_root, key.arm, key.cell, key.seed)
        worker.send({"cmd": "run", "cell": key.cell, "seed": key.seed, "hours": key.hours, "out": str(out)})
        log("run_start", run=key.run_id, worker=worker.index)

    while spawn_for_best_arm():
        pass
    try:
        while workers:
            worker, msg = events.get()
            event = msg.get("event")
            if event == "ready":
                assign(worker)
            elif event in ("done", "failed"):
                key = worker.current
                worker.current = None
                finished += 1
                if event == "done":
                    result.done.append(msg["run"])
                    log("run_done", **{k: v for k, v in msg.items() if k != "event"})
                    report(f"[{finished}/{total}] done {msg['run']}: {msg['n_calc']} calculations, "
                           f"{msg['total_s']} s")
                else:
                    result.failed.append({"run": msg["run"], "error": msg.get("error")})
                    log("run_failed", **{k: v for k, v in msg.items() if k != "event"})
                    report(f"[{finished}/{total}] FAILED {msg['run']}: {msg.get('error')}")
                assign(worker)
            elif event == "exit":
                workers.remove(worker)
                worker.log.close()
                if worker.current is not None:          # died during a run
                    key = worker.current
                    finished += 1
                    error = f"worker exited with code {msg.get('code')} during the run"
                    out = run_dir(out_root, key.arm, key.cell, key.seed)
                    out.mkdir(parents=True, exist_ok=True)
                    write_json_atomic(out / ERROR_FILE, {"run": key.run_id, "error": error})
                    result.failed.append({"run": key.run_id, "error": error})
                    log("run_failed", run=key.run_id, error=error)
                    report(f"[{finished}/{total}] FAILED {key.run_id}: {error}")
                log("worker_exit", worker=worker.index, arm=worker.arm, code=msg.get("code"))
                while spawn_for_best_arm():
                    pass
    finally:
        for worker in workers:
            worker.stop()
        for worker in workers:
            try:
                worker.proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                worker.proc.kill()
        result.wall_s = round(time.perf_counter() - t0, 1)
        log("end", done=len(result.done), failed=len(result.failed), wall_s=result.wall_s)
        progress.close()
    return result
