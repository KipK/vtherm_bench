"""Resolved specification of one run: every catalog name replaced by its values.

A run is one arm x one cell x one seed. The run specification is plain data, built from the bench description and the
catalog (``vtbench.description.cells``), and is all the simulation needs besides the algorithm adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

HOUR_S = 3600.0
DAY_S = 86400.0


@dataclass(frozen=True)
class RoomSpec:
    """Thermal room. ``one_node``: air node only. ``two_node``: air node and a heavy mass node (walls, furniture)."""

    kind: str                                  # "one_node" | "two_node"
    heater_power_w: float                      # power of the heater at full command
    air_capacity_j_per_c: float
    air_outdoor_w_per_c: float                 # air to outdoor conductance
    mass_capacity_j_per_c: float | None = None
    air_mass_w_per_c: float | None = None      # air to mass conductance
    mass_outdoor_w_per_c: float | None = None  # mass to outdoor conductance


@dataclass(frozen=True)
class EmitterSpec:
    """Emitter between the heater command and the room: a pure delay, then a chain of distinct first-order lags."""

    delay_s: float
    lags_s: tuple[float, ...]


@dataclass(frozen=True)
class SensorSpec:
    """Indoor temperature sensor.

    The sensor samples the air every ``sampling_s`` (first sample at the sampling phase), adds a uniform noise of
    half-width ``noise_half_width_c``, quantises to ``quantum_c`` and reports a sample when it differs from the last
    report by at least ``report_delta_c`` (any change when 0) and ``min_interval_s`` elapsed since the last report;
    otherwise the last sample is reported again when ``heartbeat_s`` elapsed (heartbeat).
    The outdoor value given to the algorithm is the outdoor temperature quantised to ``outdoor_quantum_c`` and
    rounded to ``outdoor_decimals``.
    """

    sampling_s: float
    quantum_c: float
    noise_half_width_c: float
    report_delta_c: float
    min_interval_s: float
    heartbeat_s: float
    outdoor_quantum_c: float
    outdoor_decimals: int = 1


@dataclass(frozen=True)
class ActuatorSpec:
    """Actuator driven by the VT cycle scheduler.

    ``switch``: one on/off switch (on for a share of each cycle). ``valve``: one valve whose opening is the whole
    percent VT retains (VT ``ThermostatOverValve``), with VT's two filters of the valve command: an opening change
    smaller than ``valve_min_change_percent`` is not applied, and a command less than ``valve_min_period_min``
    minutes after the last applied one is deferred (VT's regulation dpercent and period; 0 and 0: every command
    applied).
    """

    kind: str           # "switch" | "valve"
    cycle_min: float
    valve_min_change_percent: float = 0.0
    valve_min_period_min: int = 0


@dataclass(frozen=True)
class ShapedValveSpec(ActuatorSpec):
    """A valve whose opening goes through a remap, a mechanical play and an emission curve before it heats the room.

    A separate class so that a plain valve keeps its resolved specification (and its run key) unchanged: these fields
    are part of the specification only for a valve that sets at least one of them. The chain, in order, starting
    from the whole-percent opening VT retains:

    1. VT's opening-degree remap (``min_opening_degree``, ``max_opening_degree``, ``opening_threshold``,
       ``max_closing_degree``; None = VT's default of that setting: 0, 100, 0, 100) gives the physical opening sent
       to the valve, a whole percent;
    2. the play (``backlash_percent``, None or 0: none) gives the plug position from the successive physical
       openings;
    3. the emission curve (``emission_curve``: points (opening %, heat share %), piecewise linear between them, first
       point at 0 %, last at 100 %; None: the heat share in % is the plug position in %) gives the share of the
       heater power that reaches the emitter.
    """

    emission_curve: tuple[tuple[float, float], ...] | None = None
    min_opening_degree: int | None = None
    max_opening_degree: int | None = None
    opening_threshold: int | None = None
    max_closing_degree: int | None = None
    backlash_percent: float | None = None


@dataclass(frozen=True)
class SetpointProgram:
    """Initial setpoint and its changes, as (time s, setpoint C) sorted by time."""

    initial_c: float
    changes: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class OutdoorProgram:
    """Outdoor temperature. ``constant``: ``constant_c``. ``steps``: ``steps`` = ((from s, C), ...) sorted, the first
    at 0: the value of the last step started at or before the time."""

    kind: str           # "constant" | "steps"
    constant_c: float = 0.0
    steps: tuple[tuple[float, float], ...] = ()


# Plant change factors of a timed plant change, relative to the plant and emitter of the catalog.
PLANT_CHANGE_FACTORS = ("heater_power_factor", "emitter_lag_factor", "emitter_delay_factor", "loss_factor")


@dataclass(frozen=True)
class StartSpec:
    learning_start: str = "bootstrap"    # SmartPI learning start: "bootstrap" or "direct"


@dataclass(frozen=True)
class RandomStreams:
    """How the seed of a run is turned into random streams.

    Indoor sensor noise: ``numpy.random.default_rng(int(sha256(noise_key)[:16 hex], 16))`` with ``noise_key`` the
    template filled with the seed (``{seed}``) and the cell name (``{cell}``). Sampling phase of the indoor sensor:
    ``phase_offset_s + (seed * phase_seed_factor * sampling_s) % sampling_s``.
    """

    noise_key_template: str = "{cell}|{seed}"
    phase_offset_s: float = 3.0
    phase_seed_factor: float = 0.37


@dataclass(frozen=True)
class RunSpec:
    arm: str
    cell: str
    seed: int
    duration_s: float
    mode: str                                   # "HEAT" | "COOL"
    room: RoomSpec
    emitter: EmitterSpec
    sensor: SensorSpec
    actuator: ActuatorSpec
    outdoor: OutdoorProgram
    setpoint: SetpointProgram
    start: StartSpec = StartSpec()
    streams: RandomStreams = RandomStreams()
    # No-op queue events of the old engine (start of its metric window): each one advances the plant to its time
    # and records a trace point. Kept only to reproduce old results bit for bit.
    queue_marks_s: tuple[float, ...] = ()
    # Algorithm options of the run: the bench's, with the arm's and the cell's on top.
    algorithm_options: dict[str, Any] = field(default_factory=dict)
    # Timed service calls of the algorithm: (time s, service name, data), sorted by time.
    events: tuple[tuple[float, str, dict], ...] = ()
    # Timed plant changes: (time s, {factor name: factor}), sorted by time (``PLANT_CHANGE_FACTORS``).
    plant_changes: tuple[tuple[float, dict], ...] = ()
    # How the algorithm is driven: "product" (the arm's own handler through the plugin contract; the only mode).
    handler: str = "product"
    start_local: str = "06:00"                  # local clock time at t = 0
    # Home Assistant store stand-in: materialise each write (call the data function, JSON round trip) only when a
    # later load can read it back, i.e. when the run holds a restart event; otherwise a write is only counted.
    materialise_store_writes: bool = False

    @property
    def run_id(self) -> str:
        return f"{self.arm}/{self.cell}/seed_{self.seed}"

    @property
    def sign(self) -> int:
        return 1 if self.mode == "HEAT" else -1

    def noise_key(self) -> str:
        return self.streams.noise_key_template.format(seed=self.seed, cell=self.cell)

    def sampling_phase_s(self) -> float:
        s = float(self.sensor.sampling_s)
        return self.streams.phase_offset_s + (self.seed * self.streams.phase_seed_factor * s) % s
