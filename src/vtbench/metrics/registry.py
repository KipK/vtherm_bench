"""Registry of metrics and bench tables, by name.

A metric is a function ``f(run: RunData, **params) -> dict[str, value]`` of one run, declared with the channels it
reads (``requires(params) -> list of channel names``). A table is a function ``f(context: TableContext, **params) ->
dict`` of all the runs of a lot (pooled statistics, bench-specific summaries).

The library registers its metrics when ``vtbench.metrics`` is imported; a bench folder may hold ``metrics.py``, whose
``@metric`` and ``@table`` functions are registered for that bench only (``load_bench_module``).
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class MetricFunction:
    name: str
    func: Callable[..., dict]
    requires: Callable[[dict], list[str]]
    doc: str = ""


@dataclass(frozen=True)
class TableFunction:
    name: str
    func: Callable[..., dict]
    markdown: Callable[[dict], list[str]] | None = None
    doc: str = ""


@dataclass
class Registry:
    metrics: dict[str, MetricFunction] = field(default_factory=dict)
    tables: dict[str, TableFunction] = field(default_factory=dict)

    def merged(self, other: "Registry") -> "Registry":
        clash = (set(self.metrics) & set(other.metrics)) | (set(self.tables) & set(other.tables))
        if clash:
            raise ValueError(f"bench metrics.py redefines library names: {sorted(clash)}")
        return Registry({**self.metrics, **other.metrics}, {**self.tables, **other.tables})


LIBRARY = Registry()
_target: list[Registry] = [LIBRARY]


def metric(name: str, requires: Callable[[dict], list[str]] | list[str] | tuple[str, ...]):
    """Register ``f(run, **params) -> dict`` as the metric ``name`` reading the channels ``requires``."""
    def decorate(func):
        req = requires if callable(requires) else (lambda params, _r=tuple(requires): list(_r))
        _target[-1].metrics[name] = MetricFunction(name, func, req, (func.__doc__ or "").strip())
        return func
    return decorate


def table(name: str, markdown: Callable[[dict], list[str]] | None = None):
    """Register ``f(context, **params) -> dict`` as the table ``name`` (optional ``markdown(result) -> lines``)."""
    def decorate(func):
        _target[-1].tables[name] = TableFunction(name, func, markdown, (func.__doc__ or "").strip())
        return func
    return decorate


def load_bench_module(path: Path) -> Registry:
    """Import a bench's ``metrics.py`` and return what it registered (the library is not changed)."""
    registry = Registry()
    module_name = f"vtbench_bench_metrics_{abs(hash(str(path.resolve())))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    _target.append(registry)
    try:
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    finally:
        _target.pop()
    return registry


@dataclass
class TableContext:
    """What a table sees: every run of the lot (canonical order: arms, seeds, cells) and the bench layout."""

    runs: list[Any]
    arms: list[str]
    cells: list[str]
    seeds: list[int]
    reference_arm: str
    groups: dict = field(default_factory=dict)

    def runs_of(self, arm: str | None = None, cell: str | None = None) -> list[Any]:
        return [r for r in self.runs if (arm is None or r.arm == arm) and (cell is None or r.cell == cell)]
