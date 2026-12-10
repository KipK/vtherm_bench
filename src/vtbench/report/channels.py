"""What the report shows of a run: charts, their series and their display names and units.

The common charts (room temperature, heater) read the plant grid and the command every adapter records
(``calc.on_percent``); each algorithm adds its own charts (its learned values against the plant's). This module is
report code: changing a label or a chart changes no freeze. A new algorithm adapter adds its entry to
``ALGORITHM_CHARTS`` (otherwise its runs show the common charts only).

Series fields:
- ``source``: a recorded channel (``grid.air``, ``calc.a``) or the derived ``heater.realised`` (mean heater power of
  each bucket, in % of full power, from the cumulated energy);
- ``label``: legend text; ``reduce``: ``minmax`` (the lowest and the highest value of each bucket, in time order:
  the extremes survive) or ``mean`` (time-weighted mean of each bucket); ``scale``: multiplier (1 -> %: 100);
  ``digits``: significant digits kept; ``dash``: drawn dashed (a second series of the same arm);
- ``per_arm``: one series per arm (colour of the arm) or one series for the run set (``false``: the setpoint, the
  same for every arm of a cell).
References: record paths drawn as flat grey lines (the plant's value; ``dash``: their dash pattern); the paths
``bench_references.<name>`` read the bench's reference values of the run's cell (``references.json``).
"""

from __future__ import annotations

TEMPERATURE = {
    "key": "temperature",
    "title": "Room temperature",
    "unit": "°C",
    "series": [
        {"source": "grid.air", "label": "room air", "reduce": "minmax", "digits": 5, "per_arm": True},
        {"source": "grid.setpoint", "label": "setpoint", "reduce": "minmax", "digits": 4, "per_arm": False},
    ],
}
HEATER = {
    "key": "heater",
    "title": "Heater: command and realised power",
    "unit": "% of full power",
    "series": [
        {"source": "calc.on_percent", "label": "command", "reduce": "mean", "scale": 100.0, "digits": 4,
         "per_arm": True},
        {"source": "heater.realised", "label": "realised", "reduce": "mean", "digits": 4, "per_arm": True,
         "dash": True},
    ],
}
# Hot-water cells only (a run without the water channels shows no such chart).
WATER_TEMPERATURE = {
    "key": "water_temperature",
    "title": "Boiler water: temperature and published sensor",
    "unit": "°C",
    "series": [
        {"source": "water.temp", "label": "boiler water", "reduce": "minmax", "digits": 4, "per_arm": True},
        {"source": "water.sensor", "label": "sensor", "reduce": "minmax", "digits": 4, "per_arm": True,
         "dash": True},
    ],
}
WATER_FLOW = {
    "key": "water_flow",
    "title": "Burner and flow (share of the time)",
    "unit": "% of time",
    "series": [
        {"source": "water.burner", "label": "burner on", "reduce": "mean", "scale": 100.0, "digits": 3,
         "per_arm": True},
        {"source": "water.flow", "label": "flow", "reduce": "mean", "scale": 100.0, "digits": 3, "per_arm": True,
         "dash": True},
    ],
}
WATER_HEAT = {
    "key": "water_heat",
    "title": "Heat input to the emitter (heater power x command x flow x output factor)",
    "unit": "W",
    "series": [{"source": "water.heat_w", "label": "heat input", "reduce": "mean", "digits": 4, "per_arm": True}],
}
COMMON_CHARTS = [TEMPERATURE, HEATER, WATER_TEMPERATURE, WATER_FLOW, WATER_HEAT]

ALGORITHM_CHARTS: dict[str, list[dict]] = {
    "smartpi": [
        {"key": "model_a", "title": "Heating rate a: learned and the plant's value", "unit": "°C/min at full power",
         "series": [{"source": "calc.a", "label": "learned a", "reduce": "minmax", "digits": 5, "per_arm": True}],
         "references": [{"path": "truth.a", "label": "plant a"}]},
        {"key": "model_b", "title": "Loss rate b: learned and the plant's value", "unit": "1/min",
         "series": [{"source": "calc.b", "label": "learned b", "reduce": "minmax", "digits": 5, "per_arm": True}],
         "references": [{"path": "truth.b", "label": "plant b"}]},
        {"key": "emitter_lag", "title": "Emitter lag: response model (dead time + time constant) and the plant's",
         "unit": "s",
         "series": [{"source": "calc.emitter_lag_s", "label": "response model", "reduce": "minmax", "digits": 4,
                     "per_arm": True}],
         "references": [{"path": "truth.emitter_first_moment_s", "label": "plant emitter first moment (at the end)"}]},
    ],
    "vt_tpi": [
        {"key": "kext", "title": "Outdoor coefficient Kext: applied and the plant's value", "unit": "1/°C",
         "series": [{"source": "calc.kext", "label": "applied Kext", "reduce": "minmax", "digits": 5,
                     "per_arm": True}],
         "references": [{"path": "algorithm.reference.kext", "label": "plant Kext"}]},
        {"key": "kint", "title": "Indoor coefficient Kint: applied and the references", "unit": "1/°C",
         "series": [{"source": "calc.kint", "label": "applied Kint", "reduce": "minmax", "digits": 5,
                     "per_arm": True}],
         "references": [
             {"path": "bench_references.kint_fixed_point", "label": "fixed point of the learning (reference 1)"},
             {"path": "bench_references.kint_best_regulation", "label": "lateness plateau start (reference 2)",
              "dash": [3, 3]},
             {"path": "algorithm.reference.kint", "label": "analytic 1/(a T_cl)", "dash": [1, 4]}]},
    ],
}

# Units of the metric values of the library, by function then value name; other values: from their suffix.
VALUE_UNITS: dict[str, dict[str, str]] = {
    "model_accuracy": {"abs_rel_mean": "ratio", "rel_mean": "ratio", "rel_std": "ratio", "final_rel": "ratio",
                       "final_abs_rel": "ratio", "changes": "count", "published_share": "share"},
    "settled_regulation": {"n_windows": "count", "abs_mean_err": "°C", "mean_err": "°C", "rms": "°C", "p2p": "°C",
                           "shell_share": "share", "swing": "°C", "crossings_per_h": "per hour", "cmd_std": "command",
                           "mean_cmd": "command"},
    "comfort_grid_b": {"overshoot": "°C", "steady_error": "°C", "lateness_min": "min", "cut_undershoot": "°C",
                       "n_cuts": "count", "n_rises": "count"},
    "coefficient_tracking": {"min_ratio": "ratio", "max_ratio": "ratio", "final_ratio": "ratio",
                             "abs_rel_mean": "ratio"},
    "pulse_comfort": {"count": "count", "heated": "count", "max_above_c": "°C", "mean_above_c": "°C",
                      "max_below_c": "°C", "mean_below_c": "°C", "minutes_above": "min"},
    "calibration_outcome": {"pulses": "count", "applied_a": "flag", "applied_b": "flag", "applied_emitter_lag": "flag"},
    "kept_values_accuracy": {"kept": "flag", "a_rel": "ratio", "b_rel": "ratio", "lag_rel": "ratio",
                             "a_abs_rel": "ratio", "b_abs_rel": "ratio", "lag_abs_rel": "ratio"},
    "learning_timings": {"stage_ended": "flag"},
    "boiler_calls": {"starts": "count", "short_starts": "count", "starts_per_day": "per day", "on_share": "share"},
    "opening_without_flow": {"command_no_flow": "command", "command_flow": "command", "no_flow_share": "share"},
    "heat_delivered": {"energy_kwh": "kWh", "mean_w": "W"},
}
SUFFIX_UNITS = (("_h", "h"), ("_min", "min"), ("_s", "s"), ("_c", "°C"), ("_share", "share"), ("_count", "count"))


def charts_for(algorithm: str) -> list[dict]:
    return COMMON_CHARTS + ALGORITHM_CHARTS.get(algorithm, [])


def value_unit(function: str, value: str) -> str:
    unit = VALUE_UNITS.get(function, {}).get(value)
    if unit is not None:
        return unit
    for suffix, name in SUFFIX_UNITS:
        if value.endswith(suffix):
            return name
    return ""
