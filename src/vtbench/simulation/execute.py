"""Execution of one run in the current process: import path of the arm, the simulation, the outputs."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from .recorder import write_run
from .run import Simulation
from .spec import RunSpec


def use_import_path(paths: list[Path]) -> None:
    """Put the arm tree and the dependency roots first on the import path (one arm per process)."""
    for p in reversed([str(Path(x)) for x in paths]):
        if p in sys.path:
            sys.path.remove(p)
        sys.path.insert(0, p)


def execute_run(spec: RunSpec, adapter, out_dir: Path, *, extra: dict | None = None,
                finalize=None) -> tuple[dict, dict]:
    """Run ``spec`` and write ``trace.npz`` and ``record.json`` in ``out_dir``; return the record and the arrays.

    ``extra``: values added to the record; ``finalize(record)``: called on the record before it is written."""
    logging.disable(logging.INFO)     # the algorithm's info logs cost time and change nothing
    sim = Simulation(spec, adapter)
    record = sim.run()
    record.update(extra or {})
    if finalize is not None:
        finalize(record)
    arrays = sim.recorder.arrays(spec.duration_s)
    write_run(out_dir, arrays, record)
    return record, arrays
