"""Recorded data of one run, read by the metrics through named channels.

Channel names:

- ``grid.<name>``: the one-minute grid of the plant (``t``, ``air``, ``setpoint``, ``energy_j``);
- ``trace.<name>``: the plant trace, one point per handled event (``t``, ``air``, ``switch``);
- ``valve.<name>``: the moves of a valve actuator, one value per change of the valve (``t`` s, ``command`` physical
  opening sent to the valve %, ``plug`` plug position %, ``heat`` share of the heater power reaching the emitter %);
  the first row is the closed valve at t = 0;
- ``water.<name>``: a cell with a ``water`` section, one row per plant segment (the values in force during the
  segment that ends at ``water.t`` s, which starts at the previous row, the first at 0): ``burner`` (0/1), ``flow``
  (0/1), ``command`` (the thermostat's actuator command, 0..1), ``temp`` (boiler water C at the end of the segment),
  ``sensor`` (published water sensor value C), ``g`` (true output factor of the emitter), ``heat_w`` (mean heat input
  to the emitter over the segment, W);
- ``calc.<name>``: one value per algorithm calculation, named by the algorithm adapter (``t``, ``on_percent``, ...);
- ``state.<name>``: a boolean per calculation, true when a categorical calculation channel holds the value that the
  algorithm adapter names ``<name>`` (``calc_states`` of the adapter, for example ``guard_cut``);
- ``cycles``: one row per actuator cycle (start, end, realised power, full);
- ``record.<path>``: a value of the run record (dotted path, for example ``record.truth.b``,
  ``record.probes.b_windows``);
- ``reference.<name>``: a reference value of the run's cell measured for the bench (``references.json`` of the bench,
  written by ``vtbench reference``; for example ``reference.kint_fixed_point``). Without that file the channel is
  missing.

A channel that was not recorded is an error (``MissingChannel``), never a silent NaN. A recorded value may be None
(for example a learning stage that never ended).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

HOUR_S = 3600.0
GRID_CHANNELS = {"t": "grid_t", "air": "grid_air", "setpoint": "grid_setpoint", "energy_j": "grid_energy_j"}
TRACE_CHANNELS = {"t": "trace_t", "air": "trace_air", "switch": "trace_switch"}
VALVE_CHANNELS = {"t": "valve_t", "command": "valve_command", "plug": "valve_plug", "heat": "valve_heat"}
WATER_CHANNELS = {name: f"water_{name}"
                  for name in ("t", "burner", "flow", "command", "temp", "sensor", "g", "heat_w")}
_MISSING = object()


def _reference_hint(names) -> str:
    if any(str(n).startswith("reference.") for n in names):
        return " (no reference value for this cell: run `vtbench reference <bench>`)"
    return ""


class MissingChannel(KeyError):
    """A metric asked for a channel the run did not record."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "missing channel"


class RunData:
    """One run: its record, its arrays, and the metric values computed on it (``metrics``)."""

    def __init__(self, record: dict, arrays: dict[str, np.ndarray], *, calc_states: dict | None = None,
                 path: Path | None = None) -> None:
        self.record = record
        self.arrays = arrays
        self.path = path
        self.calc_states = dict(calc_states or {})
        self.metrics: dict[str, dict[str, Any]] = {}
        self.references: dict[str, Any] = {}       # reference values of the cell (set by the evaluation)
        fields = arrays.get("calc_fields")
        self._calc_index = {str(name): i for i, name in enumerate(fields.tolist())} if fields is not None else {}
        self._cache: dict[str, Any] = {}

    @classmethod
    def load(cls, run_dir: Path, *, calc_states: dict | None = None) -> "RunData":
        record = json.loads((run_dir / "record.json").read_text(encoding="utf-8"))
        with np.load(run_dir / "trace.npz") as npz:
            arrays = {k: npz[k] for k in npz.files}
        return cls(record, arrays, calc_states=calc_states, path=run_dir)

    # -- identity --------------------------------------------------------------------------------------------------
    @property
    def arm(self) -> str:
        return self.record["arm"]

    @property
    def cell(self) -> str:
        return self.record["cell"]

    @property
    def seed(self) -> int:
        return int(self.record["seed"])

    @property
    def run_id(self) -> str:
        return self.record["run"]

    @property
    def duration_h(self) -> float:
        return float(self.record["spec"]["duration_s"]) / HOUR_S

    @property
    def mode(self) -> str:
        return str(self.record["spec"].get("mode", "HEAT"))

    @property
    def sign(self) -> float:
        """+1 in HEAT, -1 in COOL: temperatures multiplied by it read 'beyond the setpoint' as positive overshoot."""
        return 1.0 if self.mode == "HEAT" else -1.0

    @property
    def start_local_h(self) -> float:
        """Local clock time at t = 0, in hours (channel ``record.spec.start_local``)."""
        hh, mm = str(self.channel("record.spec.start_local")).split(":")
        return int(hh) + int(mm) / 60.0

    # -- channels --------------------------------------------------------------------------------------------------
    def has(self, name: str) -> bool:
        try:
            self.channel(name)
        except MissingChannel:
            return False
        return True

    def require(self, names) -> None:
        missing = [n for n in names if not self.has(n)]
        if missing:
            raise MissingChannel(f"run {self.run_id}: channels not recorded: {', '.join(missing)}"
                                 f"{_reference_hint(missing)}")

    def channel(self, name: str) -> Any:
        if name in self._cache:
            return self._cache[name]
        value = self._resolve(name)
        if value is _MISSING:
            raise MissingChannel(f"run {self.run_id}: channel '{name}' is not recorded{_reference_hint([name])}")
        self._cache[name] = value
        return value

    def _resolve(self, name: str) -> Any:
        kind, _, rest = name.partition(".")
        if kind == "grid":
            key = GRID_CHANNELS.get(rest)
            return np.asarray(self.arrays[key], float) if key in self.arrays else _MISSING
        if kind == "trace":
            key = TRACE_CHANNELS.get(rest)
            return self.arrays[key] if key in self.arrays else _MISSING
        if kind == "valve":
            key = VALVE_CHANNELS.get(rest)
            return np.asarray(self.arrays[key], float) if key in self.arrays else _MISSING
        if kind == "water":
            key = WATER_CHANNELS.get(rest)
            return np.asarray(self.arrays[key], float) if key in self.arrays else _MISSING
        if kind == "calc":
            i = self._calc_index.get(rest)
            return self.arrays["calc"][:, i] if i is not None else _MISSING
        if kind == "state":
            if rest not in self.calc_states:
                return _MISSING
            channel, value = self.calc_states[rest]
            column = self._resolve(f"calc.{channel}")
            codes = self.record.get("codes", {}).get(channel)
            if column is _MISSING or codes is None:
                return _MISSING
            code = codes.get(value)
            return np.zeros(len(column), bool) if code is None else column == float(code)
        if kind == "reference":
            return self.references[rest] if rest in self.references else _MISSING
        if kind == "cycles" and not rest:
            return self.arrays["cycles"] if "cycles" in self.arrays else _MISSING
        if kind == "record":
            data: Any = self.record
            for part in rest.split("."):
                if isinstance(data, dict) and part in data:
                    data = data[part]
                elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
                    data = data[int(part)]
                else:
                    return _MISSING
            return data
        return _MISSING

    def demand_signed(self, name: str) -> np.ndarray:
        """A temperature channel multiplied by the demand sign (COOL runs mirrored, HEAT runs unchanged)."""
        values = self.channel(name)
        return values if self.sign > 0 else -values
