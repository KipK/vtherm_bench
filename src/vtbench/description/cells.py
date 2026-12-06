"""Resolution of the cells of a description into run specifications (catalog names replaced by values)."""

from __future__ import annotations

from .. import catalog
from ..simulation.programs import daily_setpoint_program
from ..simulation.spec import (
    HOUR_S,
    ActuatorSpec,
    EmitterSpec,
    OutdoorProgram,
    RandomStreams,
    RoomSpec,
    RunSpec,
    SensorSpec,
    StartSpec,
)
from .schema import BenchDescription, CellSpec, DescriptionError, merge_options


def _room(name: str) -> RoomSpec:
    e = catalog.entry("plants", name)
    kind = e["kind"]
    if kind not in ("one_node", "two_node"):
        raise DescriptionError(f"plant {name}: kind one_node or two_node")
    two = kind == "two_node"
    fields = ("mass_capacity_j_per_c", "air_mass_w_per_c", "mass_outdoor_w_per_c")
    if two and any(e.get(f) is None for f in fields):
        raise DescriptionError(f"plant {name}: a two_node room needs {', '.join(fields)}")
    return RoomSpec(
        kind=kind, heater_power_w=float(e["heater_power_w"]), air_capacity_j_per_c=float(e["air_capacity_j_per_c"]),
        air_outdoor_w_per_c=float(e["air_outdoor_w_per_c"]),
        mass_capacity_j_per_c=float(e["mass_capacity_j_per_c"]) if two else None,
        air_mass_w_per_c=float(e["air_mass_w_per_c"]) if two else None,
        mass_outdoor_w_per_c=float(e["mass_outdoor_w_per_c"]) if two else None,
    )


def _emitter(name: str) -> EmitterSpec:
    e = catalog.entry("emitters", name)
    return EmitterSpec(delay_s=float(e["delay_s"]), lags_s=tuple(float(x) for x in e["lags_s"]))


def _sensor(name: str) -> SensorSpec:
    e = catalog.entry("sensors", name)
    return SensorSpec(
        sampling_s=float(e["sampling_s"]), quantum_c=float(e["quantum_c"]),
        noise_half_width_c=float(e["noise_half_width_c"]), report_delta_c=float(e["report_delta_c"]),
        min_interval_s=float(e["min_interval_s"]), heartbeat_s=float(e["heartbeat_s"]),
        outdoor_quantum_c=float(e["outdoor_quantum_c"]), outdoor_decimals=int(e.get("outdoor_decimals", 1)),
    )


def _actuator(name: str) -> ActuatorSpec:
    e = catalog.entry("actuators", name)
    if e["kind"] != "switch":
        raise DescriptionError(f"actuator {name}: only the switch actuator is supported so far")
    return ActuatorSpec(kind="switch", cycle_min=float(e["cycle_min"]))


def run_spec(description: BenchDescription, arm: str, cell_name: str, seed: int,
             duration_h: float | None = None) -> RunSpec:
    if arm not in description.arms:
        raise DescriptionError(f"unknown arm '{arm}'")
    if cell_name not in description.cells:
        raise DescriptionError(f"unknown cell '{cell_name}'")
    hours = duration_h if duration_h is not None else description.duration_h
    if hours is None:
        raise DescriptionError("duration_h is not given")
    cell: CellSpec = description.cells[cell_name]
    duration_s = float(hours) * HOUR_S
    setpoint = daily_setpoint_program([(str(x["at"]), float(x["c"])) for x in cell.setpoint["daily"]],
                                      description.start_local, duration_s)
    streams = RandomStreams()
    if "noise_stream_key" in cell.legacy:
        streams = RandomStreams(noise_key_template=str(cell.legacy["noise_stream_key"]))
    return RunSpec(
        arm=arm, cell=cell_name, seed=int(seed), duration_s=duration_s, mode=cell.mode,
        room=_room(cell.plant), emitter=_emitter(cell.emitter), sensor=_sensor(cell.sensor),
        actuator=_actuator(cell.actuator),
        outdoor=OutdoorProgram(kind="constant", constant_c=float(cell.outdoor["constant_c"])),
        setpoint=setpoint,
        start=StartSpec(learning_start=str(cell.start.get("learning_start", "bootstrap"))),
        streams=streams,
        queue_marks_s=tuple(float(h) * HOUR_S for h in cell.legacy.get("queue_marks_h", [])),
        algorithm_options=merge_options(description.algorithm_options, description.arms[arm].options, cell.options,
                                        where=f"arm {arm}, cell {cell_name}"),
        events=tuple((float(h) * HOUR_S, service, dict(data)) for h, service, data in cell.events),
        handler=description.handler,
        start_local=description.start_local,
        # No timed event restarts Home Assistant yet (restart events come with the benches that need them): nothing
        # reads a store back during a run, so its writes are counted, not materialised.
        materialise_store_writes=False,
    )
