"""Algorithm adapters: what the bench needs to know about each algorithm under test.

The simulation core drives any algorithm through Versatile Thermostat: the arm's own handler, created by its
``vtherm_api`` factory (or as VT builds it) and called through the plugin contract (``product_handler.py``). An
adapter adds what is specific to one algorithm: its factory and configuration, which packages must come from the arm
tree, which internal values are recorded, and which services the timed events may call.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ImportCheck:
    """Modules imported by the isolation check and the package that must resolve inside the arm tree."""

    arm_package: str
    modules: tuple[str, ...]


class AlgorithmAdapter:
    name: str = ""
    import_check: ImportCheck
    # Named states of the categorical calculation channels, for the metrics (``state.<name>`` channels):
    # name -> (calculation channel, recorded value).
    calc_states: dict[str, tuple[str, str]] = {}
    # Services the timed events of a cell may call: name -> data keys with their defaults.
    services: dict[str, dict] = {}
    # Source files of the tool (relative to the package root) used only by this adapter: they are part of the freeze
    # of its benches only.
    source_files: tuple[str, ...] = ()

    def check_event(self, service: str, data: dict) -> None:
        """Refuse a timed event that names an unknown service or data key of this algorithm."""
        if service not in self.services:
            raise ValueError(f"algorithm '{self.name}' has no service '{service}' (known: {sorted(self.services)})")
        unknown = set(data) - set(self.services[service])
        if unknown:
            raise ValueError(f"service '{service}': unknown data keys {sorted(unknown)} "
                             f"(known: {sorted(self.services[service])})")

    def check_run(self, spec) -> None:
        """Refuse a run specification the algorithm cannot take (options that need a section of the cell)."""

    def dependency_packages(self) -> dict[str, str]:
        """Dependency name of the description -> top-level package it provides."""
        return {}


_REGISTRY: dict[str, AlgorithmAdapter] = {}


def register(adapter: AlgorithmAdapter) -> AlgorithmAdapter:
    _REGISTRY[adapter.name] = adapter
    return adapter


def all_adapters() -> dict[str, AlgorithmAdapter]:
    from . import smartpi, vt_tpi  # noqa: F401  (registers the built-in adapters)

    return dict(_REGISTRY)


def get_adapter(name: str) -> AlgorithmAdapter:
    all_adapters()
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(f"unknown algorithm '{name}' (known: {sorted(_REGISTRY)})") from None
