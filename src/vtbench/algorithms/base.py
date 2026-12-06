"""Algorithm adapters: what the bench needs to know about each algorithm under test.

The simulation core drives any algorithm through Versatile Thermostat: by default the arm's own plugin handler,
created by its ``vtherm_api`` factory and called through the plugin contract (``product_handler.py``); a bench may name
a replica handler of the adapter instead (``handler`` of the description). An adapter adds what is specific to one
algorithm: its factory and configuration, which packages must come from the arm tree, which internal values are
recorded, and which services the timed events may call.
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

    def dependency_packages(self) -> dict[str, str]:
        """Dependency name of the description -> top-level package it provides."""
        return {}


_REGISTRY: dict[str, AlgorithmAdapter] = {}


def register(adapter: AlgorithmAdapter) -> AlgorithmAdapter:
    _REGISTRY[adapter.name] = adapter
    return adapter


def get_adapter(name: str) -> AlgorithmAdapter:
    from . import smartpi  # noqa: F401  (registers the built-in adapters)

    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(f"unknown algorithm '{name}' (known: {sorted(_REGISTRY)})") from None
