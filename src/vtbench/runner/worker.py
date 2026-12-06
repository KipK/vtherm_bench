"""A persistent worker process: runs of one arm, one after the other (``python -m vtbench.runner.worker``).

The worker puts the arm snapshot and the dependency roots first on the import path once, so the algorithm and Home
Assistant are imported once for all its runs. It reads one JSON request per line on stdin and answers one JSON line
per request on its protocol stream (the original stdout; anything the simulation prints goes to stderr):

- start: ``{"bench", "config", "arm", "sys_path", "owners", "arm_snapshot", "freeze_id", "evaluation_id"}`` (argv)
- request ``{"cmd": "run", "cell", "seed", "hours", "out"}`` -> ``{"event": "done" | "failed", ...}`` (with the
  process's peak resident memory so far, ``peak_rss_mb``)
- request ``{"cmd": "stop"}`` or end of input -> exit.

A run writes ``trace.npz``, ``record.json`` and ``metrics.json`` atomically in its folder; a failed run writes
``error.json`` (traceback) and the worker goes on with the next request.

Memory: the objects of a run (simulation, algorithm, recorder rows, record, arrays, metric data) reference each
other in cycles, which only Python's cyclic garbage collector frees, and its full collections are rare: without help a
persistent worker kept the garbage of earlier runs and grew by about 13 MB per 48 h run of a SmartPI arm. So each run
is made in a function whose locals die when it returns, and the worker then collects the garbage before it answers;
its peak memory stays flat from run to run.
"""

from __future__ import annotations

import gc
import json
import os
import resource
import sys
import time
import traceback
from pathlib import Path


def import_origins(owners: dict[str, str]) -> dict:
    """Modules of the owned packages loaded from outside their snapshot (``owners``: package -> root)."""
    outside, checked = [], 0
    for name, module in list(sys.modules.items()):
        for prefix, root in owners.items():
            if name == prefix or name.startswith(prefix + "."):
                files = [getattr(module, "__file__", None)] + list(getattr(module, "__path__", []) or [])
                files = [f for f in files if f]
                if not files:
                    continue
                checked += 1
                if any(not os.path.realpath(f).startswith(root.rstrip("/") + "/") for f in files):
                    outside.append(name)
    return {"checked": checked, "outside": sorted(outside)}


def peak_rss_mb() -> float:
    """Peak resident memory of this process so far, in MB (Linux reports kilobytes)."""
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


def main() -> int:
    init = json.loads(sys.argv[1])
    proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
    os.dup2(2, 1)                    # the simulation's own prints go to the log, never to the protocol stream
    sys.stdout = sys.stderr

    def send(message: dict) -> None:
        proto.write(json.dumps(message) + "\n")
        proto.flush()

    from ..algorithms import get_adapter
    from ..description import load_description
    from ..description.cells import run_spec
    from ..evaluation.lot import ERROR_FILE, compute_run_metrics, write_json_atomic, write_run_metrics
    from ..evaluation.spec import parse_evaluation
    from ..metrics import RunData
    from ..simulation.execute import execute_run, use_import_path

    description = load_description(Path(init["bench"]))
    adapter = get_adapter(description.algorithm)
    evaluation = parse_evaluation(description)
    use_import_path([Path(p) for p in init["sys_path"]])

    def run_one(request: dict, out: Path, run_id: str, t0: float) -> dict:
        """One run; everything it builds is local and becomes garbage when it returns."""
        spec = run_spec(description, init["arm"], request["cell"], int(request["seed"]), request.get("hours"))
        out.mkdir(parents=True, exist_ok=True)
        (out / ERROR_FILE).unlink(missing_ok=True)
        extra = {"freeze_id": init.get("freeze_id"), "arm_snapshot": init.get("arm_snapshot"), "imports": None}
        record, arrays = execute_run(spec, adapter, out, extra=extra,
                                     finalize=lambda rec: rec.update(imports=import_origins(init["owners"])))
        metrics_s = None
        if evaluation.metrics:
            m0 = time.perf_counter()
            # the record as written (JSON), so that these values equal a later recomputation from the files
            written = json.loads(json.dumps(record, default=str))
            run = RunData(written, arrays, calc_states=adapter.calc_states, path=out)
            write_run_metrics(out, init.get("evaluation_id"), compute_run_metrics(run, evaluation))
            metrics_s = round(time.perf_counter() - m0, 2)
        return {"event": "done", "run": run_id, "n_calc": record["n_calc"], "wall_s": record["wall_s"],
                "metrics_s": metrics_s}

    send({"event": "ready", "pid": os.getpid()})
    for line in sys.stdin:
        request = json.loads(line)
        if request.get("cmd") != "run":
            break
        out = Path(request["out"])
        run_id = f"{init['arm']}/{request['cell']}/seed_{request['seed']}"
        t0 = time.perf_counter()
        try:
            message = run_one(request, out, run_id, t0)
        except Exception as err:  # noqa: BLE001  a failed run is recorded, the lot goes on
            text = traceback.format_exc()
            print(text, file=sys.stderr, flush=True)
            try:
                out.mkdir(parents=True, exist_ok=True)
                write_json_atomic(out / ERROR_FILE, {"run": run_id, "error": text})
            except OSError:
                pass
            message = {"event": "failed", "run": run_id, "error": f"{type(err).__name__}: {err}"}
            del err                       # the traceback holds the frames of the failed run
        gc.collect()                      # the run's objects form reference cycles: free them before the next run
        send({**message, "total_s": round(time.perf_counter() - t0, 1), "peak_rss_mb": peak_rss_mb()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
