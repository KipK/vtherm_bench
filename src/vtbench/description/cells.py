"""Resolution of the cells of a description into run specifications (catalog names replaced by values)."""

from __future__ import annotations

from .. import catalog
from ..simulation.programs import daily_setpoint_program
from ..simulation.spec import (
    HOUR_S,
    ActuatorSpec,
    AnticycleBoilerSpec,
    EmitterSpec,
    OutdoorProgram,
    RandomStreams,
    RoomSpec,
    RunSpec,
    SensorSpec,
    ShapedValveSpec,
    StartSpec,
    VtThresholdBoilerSpec,
    WaterRunSpec,
    WaterSensorSpec,
    WaterSpec,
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


VALVE_SHAPE_FIELDS = ("emission_curve", "min_opening_degree", "max_opening_degree", "opening_threshold",
                      "max_closing_degree", "backlash_percent")


def _whole_percent(name: str, field: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) != int(value) \
            or not 0 <= int(value) <= 100:
        raise DescriptionError(f"actuator {name}: {field} must be a whole percent from 0 to 100, got {value!r}")
    return int(value)


def _emission_curve(name: str, points) -> tuple[tuple[float, float], ...]:
    """Validated emission curve: pairs (opening %, heat share %), the first at 0 %, the last at 100 %, openings
    strictly increasing, shares from 0 to 100 and not decreasing."""
    bad = f"actuator {name}: emission_curve"
    if not isinstance(points, (list, tuple)) or len(points) < 2:
        raise DescriptionError(f"{bad} must hold at least two points [opening %, heat share %]")
    curve = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2 \
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in point):
            raise DescriptionError(f"{bad}: each point is [opening %, heat share %], got {point!r}")
        curve.append((float(point[0]), float(point[1])))
    if curve[0][0] != 0.0 or curve[-1][0] != 100.0:
        raise DescriptionError(f"{bad} must start at opening 0 and end at opening 100")
    if any(b[0] <= a[0] for a, b in zip(curve, curve[1:])):
        raise DescriptionError(f"{bad}: openings must be strictly increasing")
    if any(not 0.0 <= y <= 100.0 for _x, y in curve) or any(b[1] < a[1] for a, b in zip(curve, curve[1:])):
        raise DescriptionError(f"{bad}: heat shares must be within 0..100 and not decreasing")
    return tuple(curve)


def _shaped_valve(name: str, e: dict) -> dict:
    """The fields of a ``ShapedValveSpec`` held by a valve entry (empty: a plain valve)."""
    out: dict = {}
    if e.get("emission_curve") is not None:
        out["emission_curve"] = _emission_curve(name, e["emission_curve"])
    for field in ("min_opening_degree", "max_opening_degree", "opening_threshold", "max_closing_degree"):
        if e.get(field) is not None:
            out[field] = _whole_percent(name, field, e[field])
    if out.get("min_opening_degree", 0) >= out.get("max_opening_degree", 100):
        raise DescriptionError(f"actuator {name}: min_opening_degree must be below max_opening_degree")
    if e.get("backlash_percent") is not None:
        play = e["backlash_percent"]
        if isinstance(play, bool) or not isinstance(play, (int, float)) or not 0.0 <= float(play) < 100.0:
            raise DescriptionError(f"actuator {name}: backlash_percent must be a number from 0 to below 100")
        out["backlash_percent"] = float(play)
    return out


def _actuator(name: str) -> ActuatorSpec:
    e = catalog.entry("actuators", name)
    kind = e["kind"]
    if kind == "switch":
        if "valve_min_change_percent" in e or "valve_min_period_min" in e or any(f in e for f in VALVE_SHAPE_FIELDS):
            raise DescriptionError(f"actuator {name}: the valve settings belong to a valve actuator")
        return ActuatorSpec(kind="switch", cycle_min=float(e["cycle_min"]))
    if kind == "valve":
        base = dict(kind="valve", cycle_min=float(e["cycle_min"]),
                    valve_min_change_percent=float(e.get("valve_min_change_percent", 0.0)),
                    valve_min_period_min=int(e.get("valve_min_period_min", 0)))
        shape = _shaped_valve(name, e)
        return ShapedValveSpec(**base, **shape) if shape else ActuatorSpec(**base)
    raise DescriptionError(f"actuator {name}: kind switch or valve")


def _outdoor(program: dict) -> OutdoorProgram:
    if "constant_c" in program:
        return OutdoorProgram(kind="constant", constant_c=float(program["constant_c"]))
    return OutdoorProgram(kind="steps",
                          steps=tuple((float(x["from_h"]) * HOUR_S, float(x["c"])) for x in program["steps"]))


def _water(data: dict) -> WaterSpec:
    boiler = dict(data["boiler"])
    kind = boiler.pop("kind")
    return WaterSpec(
        emitter=data["emitter"], supply_c=data["supply_c"], heat_lag_s=data["heat_lag_s"],
        cool_tau_s=data["cool_tau_s"], idle_c=data["idle_c"], pump_during_pause=data["pump_during_pause"],
        boiler=AnticycleBoilerSpec(**boiler) if kind == "anticycle" else VtThresholdBoilerSpec(**boiler),
        sensor=WaterSensorSpec(**data["sensor"]))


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
    water = {"water": _water(cell.water)} if cell.water else {}
    return (WaterRunSpec if water else RunSpec)(
        arm=arm, cell=cell_name, seed=int(seed), duration_s=duration_s, mode=cell.mode,
        room=_room(cell.plant), emitter=_emitter(cell.emitter), sensor=_sensor(cell.sensor),
        actuator=_actuator(cell.actuator),
        outdoor=_outdoor(cell.outdoor),
        setpoint=setpoint,
        start=StartSpec(learning_start=str(cell.start.get("learning_start", "bootstrap"))),
        streams=streams,
        queue_marks_s=tuple(float(h) * HOUR_S for h in cell.legacy.get("queue_marks_h", [])),
        algorithm_options=merge_options(description.algorithm_options, description.arms[arm].options, cell.options,
                                        where=f"arm {arm}, cell {cell_name}"),
        events=tuple((float(h) * HOUR_S, service, dict(data)) for h, service, data, arms in cell.events
                     if arms is None or arm in arms),
        plant_changes=tuple((float(h) * HOUR_S, dict(factors)) for h, factors in cell.plant_changes),
        handler=description.handler,
        start_local=description.start_local,
        # No timed event restarts Home Assistant yet (restart events come with the benches that need them): nothing
        # reads a store back during a run, so its writes are counted, not materialised.
        materialise_store_writes=False,
        **water,
    )
