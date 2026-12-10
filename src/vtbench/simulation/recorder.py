"""Recording of a run.

Three kinds of data:
- plant trace: one point after every plant advance (each popped event and the end of the run): time, air temperature,
  setpoint, cumulated heater energy (J), switch state. The fixed-grid channels (one minute) are taken from it at the
  end: air and setpoint at the last point at or before each grid time, energy interpolated linearly.
- calculation channels: one row per algorithm calculation, numeric, named by the algorithm adapter; categorical values
  are coded by order of first appearance (code tables kept in the record).
- events and probes: cycles (start, end, realised power, full), counters, algorithm probes (``probes`` mapping);
- valve moves (valve actuators only): one row per change of the valve, ``valve_t`` (s), ``valve_command`` (physical
  opening sent to the valve, %), ``valve_plug`` (plug position after the play, %), ``valve_heat`` (share of the
  heater power reaching the emitter, %); the first row is the closed valve at t = 0.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np

GRID_STEP_S = 60.0


class Recorder:
    def __init__(self) -> None:
        self.trace_t: list[float] = []
        self.trace_air: list[float] = []
        self.trace_setpoint: list[float] = []
        self.trace_energy: list[float] = []
        self.trace_switch: list[bool] = []
        self.energy_j = 0.0
        self.calc_fields: tuple[str, ...] = ()
        self.calc_rows: list[list[float]] = []
        self.codes: dict[str, dict[str, int]] = {}
        self.cycles: list[tuple] = []
        self._cycle_t0: float | None = None
        self.probes: dict[str, Any] = {}
        # Moves of the valve of a valve actuator (rows [t s, physical opening %, plug position %, heat share %],
        # the list of the valve command); None for a switch.
        self.valve_moves: list[list[float]] | None = None
        # Hot-water cell: one row per plant segment, columns ``water.CHANNELS``; None without a water section.
        self.water_rows: list[list[float]] | None = None

    # -- plant trace ---------------------------------------------------------------------------------------------
    def plant_point(self, t: float, air: float, setpoint: float | None, energy_step_j: float, switch_on: bool) -> None:
        self.energy_j += energy_step_j
        self.trace_t.append(float(t))
        self.trace_air.append(float(air))
        self.trace_setpoint.append(float(setpoint) if setpoint is not None else float("nan"))
        self.trace_energy.append(self.energy_j)
        self.trace_switch.append(bool(switch_on))

    def grid(self, duration_s: float) -> dict[str, np.ndarray]:
        tt = np.asarray(self.trace_t)
        grid = np.arange(0.0, float(duration_s) + 1e-9, GRID_STEP_S)
        idx = np.clip(np.searchsorted(tt, grid, side="right") - 1, 0, len(tt) - 1)
        return {"t": grid, "air": np.asarray(self.trace_air)[idx], "setpoint": np.asarray(self.trace_setpoint)[idx],
                "energy_j": np.interp(grid, tt, np.asarray(self.trace_energy))}

    # -- calculation channels ------------------------------------------------------------------------------------
    def set_calc_fields(self, fields: tuple[str, ...]) -> None:
        self.calc_fields = tuple(fields)

    def code(self, channel: str, value: str) -> float:
        table = self.codes.setdefault(channel, {})
        if value not in table:
            table[value] = len(table)
        return float(table[value])

    def calc_row(self, row: list[float]) -> None:
        self.calc_rows.append(row)

    # -- cycles --------------------------------------------------------------------------------------------------
    def cycle_open(self, t: float) -> None:
        self._cycle_t0 = t

    def cycle_close(self, t: float, e_eff: float | None, full: bool) -> None:
        if self._cycle_t0 is None:
            return
        self.cycles.append((self._cycle_t0, t, e_eff, bool(full)))
        self._cycle_t0 = None

    # -- output --------------------------------------------------------------------------------------------------
    def arrays(self, duration_s: float) -> dict[str, np.ndarray]:
        g = self.grid(duration_s)
        calc = (np.asarray(self.calc_rows, dtype=np.float64) if self.calc_rows
                else np.zeros((0, len(self.calc_fields))))
        cycles = np.asarray([[c[0], c[1], np.nan if c[2] is None else c[2], float(c[3])] for c in self.cycles],
                            dtype=np.float64).reshape(-1, 4)
        arrays = {
            "grid_t": g["t"].astype(np.float64), "grid_air": g["air"].astype(np.float32),
            "grid_setpoint": g["setpoint"].astype(np.float32), "grid_energy_j": g["energy_j"].astype(np.float64),
            "trace_t": np.asarray(self.trace_t, dtype=np.float64), "trace_air": np.asarray(self.trace_air, dtype=np.float64),
            "trace_switch": np.asarray(self.trace_switch, dtype=bool),
            "calc": calc, "calc_fields": np.asarray(self.calc_fields),
            "cycles": cycles, "cycle_fields": np.asarray(("t_start", "t_end", "realised_power", "full")),
        }
        if self.valve_moves is not None:
            moves = np.asarray(self.valve_moves, dtype=np.float64).reshape(-1, 4)
            arrays.update({"valve_t": moves[:, 0], "valve_command": moves[:, 1], "valve_plug": moves[:, 2],
                           "valve_heat": moves[:, 3]})
        if self.water_rows is not None:
            from .water import CHANNELS

            rows = np.asarray(self.water_rows, dtype=np.float64).reshape(-1, len(CHANNELS))
            arrays.update({f"water_{name}": rows[:, i] for i, name in enumerate(CHANNELS)})
        return arrays


def write_run(out_dir: Path, arrays: dict[str, np.ndarray], record: dict) -> None:
    """Write ``trace.npz`` and ``record.json`` atomically (temporary file then rename)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / "trace.tmp.npz"
    np.savez_compressed(tmp, **arrays)
    os.replace(tmp, out_dir / "trace.npz")
    tmp = out_dir / "record.json.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, default=str)
    os.replace(tmp, out_dir / "record.json")
