"""SmartPI adapter. Every private SmartPI name used by the bench belongs in this module.

An arm is driven by its own handler (``vtherm_smartpi/handler.py``), created by the plugin factory (``factory.py``)
with a simulated VT thermostat runtime and Home Assistant stand-ins (``algorithms/product_handler.py``). The plugin
configuration is the product defaults, overridden by the plugin options given in ``algorithm_options.config`` and by
the cell's learning start.

Read-only probes: one row of named values per calculation, the b-window learning events, the estimator state at
build and at the end, an hourly learning row, the measurement pulses, the calibrations and the timed service calls. Probes read SmartPI's published diagnostics
(the live tree its diagnostic sensor publishes, read by dashboards, schema pinned by SmartPI's tests) for every value
published there; the values it does not publish are read from its objects through the internal probes declared in
``INTERNAL_PROBES``, the only place of this module that names SmartPI's attributes for the probes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .base import AlgorithmAdapter, ImportCheck, register
from .product_handler import ProductHandlerDriver
from ..simulation.ha_standins import SimConfigEntry

if TYPE_CHECKING:  # pragma: no cover
    from ..simulation.run import Simulation
    from ..simulation.spec import RunSpec

HOUR_S = 3600.0
B_WINDOW_U_MAX = 0.05   # learn calls with a command share below this are b (passive) windows

HANDLER_PRODUCT = "product"

# Options of the bench description (``algorithm_options``) and their defaults.
OPTIONS: dict[str, Any] = {
    "name": "vtbench",
    # Home position (latitude, longitude) of the Home Assistant configuration; None: unknown position.
    "home_position": None,
    # Plugin options (keys of the plugin's DEFAULT_OPTIONS) that replace the product defaults.
    "config": {},
    # Hot-water option of the SmartPI thermostat (None: not configured), for a cell with a ``water`` section:
    # ``{curve: bool, emitter: radiator|floor, use_sensor: bool, heating_unavailable: bool}`` (``WATER_OPTION_KEYS``).
    "water": None,
}
# Keys of the ``water`` option and their defaults (``curve`` is required).
WATER_OPTION_KEYS: dict[str, Any] = {"curve": None, "emitter": "radiator", "use_sensor": False,
                                     "heating_unavailable": False}
WATER_EMITTERS = ("radiator", "floor")

# Services the timed events of a cell may call, with their data keys and defaults. ``request_calibration``: the
# calibration request of the user (the plugin's ``force_smartpi_calibration`` service, which Home Assistant routes to
# the handler of the thermostat: ``SmartPIHandler.service_force_smartpi_calibration``).
SERVICES: dict[str, dict[str, Any]] = {
    "request_calibration": {},
}

CALC_FIELDS = (
    "t", "air", "published", "setpoint", "kp", "ki", "integral", "u_ff", "on_percent", "integral_mode", "a", "b",
    "u_cmd", "u_p", "in_deadband", "in_core_band", "hvac_off", "integral_hold_source", "deadband_p_mode",
    "b_history_len", "b_windows_seen", "b_windows_dropped", "b_held", "b_ok_count",
    # learning start, pulses, calibration, response model (published)
    "phase", "start_pulse_step", "calibration_state", "pulses_done", "calibration_pulses", "values_kept",
    "a_history_len", "dead_time_s", "response_time_constant_s", "emitter_lag_s", "response_model_published",
    # hot-water option (published live.water; NaN when the arm's SmartPI has no water block)
    "water_factor", "water_temp_filtered",
)
# Published phases of the learning stage (the first model is not published): the bootstrap's and the direct start's.
LEARNING_STAGE_PHASES = ("Hysteresis", "Learning")
# Columns of the pulse probe rows (simulation seconds; NaN: step not reached).
PULSE_FIELDS = ("start_s", "end_s", "heat_start_s", "heat_end_s", "calibration", "requested", "heated", "ended")
# Published values of the learning start and of the calibration kept in the record (``values_kept_at`` and
# ``last_time`` are local date texts of the machine's time zone: left out).
START_KEYS = ("mode", "pulses_done", "values_kept", "kept_a", "kept_b", "kept_lag_s")
CALIBRATION_KEYS = ("state", "pulses_done", "result", "last_request", "reading_a", "reading_b", "reading_lag_s",
                    "in_force_a", "in_force_b", "in_force_lag_s", "corrected", "heating_rate_decision", "automatic")
# Published words of the quantities a calibration corrected, and their names in the record.
CORRECTED_NAMES = {"heating rate": "a", "loss coefficient": "b"}
B_WINDOW_FIELDS = ("t", "since_cut_s", "b_sample", "window_start_since_cut_s", "window_end_since_cut_s", "added",
                   "cut_monotonic")
HOURLY_FIELDS = ("t_h", "a", "b", "deadtime_heat_s", "deadtime_cool_s", "deadtime_heat_reliable",
                 "deadtime_cool_reliable", "phase")


def check_water_option(water: Any) -> dict | None:
    """The ``water`` option validated and completed with its defaults (None: not configured)."""
    if water is None:
        return None
    if not isinstance(water, dict):
        raise ValueError("smartpi option water: expected a mapping (curve, emitter, use_sensor, heating_unavailable)")
    unknown = set(water) - set(WATER_OPTION_KEYS)
    if unknown:
        raise ValueError(f"smartpi option water: unknown keys {sorted(unknown)} (known: {sorted(WATER_OPTION_KEYS)})")
    if "curve" not in water:
        raise ValueError("smartpi option water: 'curve' is required")
    out = {**WATER_OPTION_KEYS, **water}
    for key in ("curve", "use_sensor", "heating_unavailable"):
        if not isinstance(out[key], bool):
            raise ValueError(f"smartpi option water.{key}: expected true or false")
    if out["emitter"] not in WATER_EMITTERS:
        raise ValueError(f"smartpi option water.emitter: one of {list(WATER_EMITTERS)}")
    return out


def water_entry_options(water: dict, plugin_const) -> dict:
    """The per-thermostat entry keys of the plugin that carry the ``water`` option, with the entity ids of the
    simulated Home Assistant (``simulation/water.py``)."""
    from ..simulation.water import HEATING_UNAVAILABLE_ENTITY, SENSOR_ENTITY

    names = {"curve": "CONF_SMART_PI_WATER_CURVE", "emitter": "CONF_SMART_PI_WATER_EMITTER",
             "use_sensor": "CONF_SMART_PI_WATER_USE_SENSOR", "sensor": "CONF_SMART_PI_WATER_SENSOR",
             "unavailable": "CONF_SMART_PI_HEATING_UNAVAILABLE_ENTITY"}
    missing = [n for n in names.values() if not hasattr(plugin_const, n)]
    if missing:
        raise ValueError(f"the arm's SmartPI has no hot-water option (no {', '.join(missing)})")
    key = {k: getattr(plugin_const, n) for k, n in names.items()}
    out = {key["curve"]: water["curve"], key["emitter"]: water["emitter"], key["use_sensor"]: water["use_sensor"]}
    if water["use_sensor"]:
        out[key["sensor"]] = SENSOR_ENTITY
    if water["heating_unavailable"]:
        out[key["unavailable"]] = HEATING_UNAVAILABLE_ENTITY
    return out


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


# -- published diagnostics ---------------------------------------------------------------------------------------------
# Blocks of the published tree the probes read (``SmartPI.get_published_diagnostics()``). They are built with the
# product's own block builders, these blocks only: on a 24 h product run of 0f91763 the whole tree after every
# calculation cost 12 % of the run, the first six blocks 6 % (the whole tree adds the analysis, setpoint, governance
# and room model blocks). Building them changes nothing in the run (checked: identical runs with and without).
DIAGNOSTIC_BLOCKS = ("control", "power", "temperature", "model", "learning", "feedforward", "calibration")


class ProbeError(RuntimeError):
    """A value the bench reads is missing from the arm (published diagnostics or internal probe)."""


def published_diagnostics(algo) -> dict:
    """The blocks ``DIAGNOSTIC_BLOCKS`` of the arm's published diagnostics, as its own builders make them."""
    from custom_components.vtherm_smartpi.smartpi import diagnostics as dg

    tau = algo.est.tau_reliability()
    return {"control": dg._build_control(algo), "power": dg._build_power(algo),
            "temperature": dg._build_temperature(algo), "model": dg._build_model(algo, tau),
            "learning": dg._build_learning(algo, tau.reliable), "feedforward": dg._build_feedforward(algo),
            "calibration": dg._build_calibration(algo)}


def _published(tree: dict, path: str, arm: str):
    """A value of the published tree (``block.key``); a missing key stops the run with the arm and the path."""
    block, key = path.split(".", 1)
    try:
        return tree[block][key]
    except KeyError:
        raise ProbeError(f"arm {arm}: SmartPI's published diagnostics have no '{path}'") from None


def _ratio(percent) -> float:
    """A published percent value (rounded to 0.1 %) as the command ratio 0..1."""
    return _f(percent) / 100.0


def _plain(value) -> str:
    """A published categorical value as text (an enumeration member by its value)."""
    return str(getattr(value, "value", value))


def _emitter_lag_s(model: dict) -> float:
    """Emitter lag of the published response model: dead time + response time constant (NaN without a model)."""
    dead, tau = model.get("dead_time_s"), model.get("response_time_constant_s")
    return float("nan") if dead is None or tau is None else float(dead) + float(tau)


# -- internal probes ---------------------------------------------------------------------------------------------------
# The values SmartPI does not publish, by attribute path from the algorithm. ``required``: an arm without the
# attribute stops the run (ProbeError naming the arm and the attribute); not required: the attribute of a b-episode
# variant of the estimator, absent from the other arms (read as absent).
INTERNAL_PROBES: dict[str, tuple[str, bool]] = {
    # calculation row and summary
    "deadband_c": ("deadband_c", True),                        # deadband width (in_core_band, settled metrics)
    "a_history": ("est.a_meas_hist", True),                    # accepted a samples (summary)
    "deadtime_heat_s": ("dt_est.deadtime_heat_s", True),       # published for the active mode only
    "deadtime_cool_s": ("dt_est.deadtime_cool_s", True),
    "deadtime_heat_reliable": ("dt_est.deadtime_heat_reliable", True),
    "deadtime_cool_reliable": ("dt_est.deadtime_cool_reliable", True),
    "response_lag_s": ("learn_win.response_lag.lag_s", False),  # trees with a response lag estimator
    # b-window learning events (``est.learn`` wrapped): the b history, its accepted count and the passive cut
    "learn": ("est.learn", True),
    "b_history": ("est.b_meas_hist", True),
    "b_ok_count": ("est.learn_ok_count_b", True),
    "passive_cut": ("learn_win._steps._off_start", True),
    # b-episode variants of the estimator (patched arms of the b-episode benches)
    "b_variant": ("est.b_variant", False),
    "b_variant_x": ("est.b_variant_x", False),
    "b_windows_seen": ("est.b_win_seen", False),
    "b_windows_dropped": ("est.b_win_dropped", False),
    "b_held": ("est._ep_held", False),
    "b_episode_log": ("est.b_episode_log", False),
    # measurement pulses (SmartPI publishes only the step of the pulse in progress and the count): the pulses ended and
    # the one in progress, with the times of their steps (monotonic seconds)
    "pulse_history": ("_start.pulse.history", True),
    "pulse_current": ("_start.pulse.current", True),
}
_ABSENT = object()


def internal(algo, name: str, arm: str, default: Any = None) -> Any:
    """The internal probe ``name`` (``INTERNAL_PROBES``); an optional one the arm lacks gives ``default``."""
    path, required = INTERNAL_PROBES[name]
    value = algo
    for attr in path.split("."):
        value = getattr(value, attr, _ABSENT)
        if value is _ABSENT:
            if required:
                raise ProbeError(f"arm {arm}: SmartPI has no '{path}' (internal probe '{name}')")
            return default
    return value


def has_internal(algo, name: str) -> bool:
    return internal(algo, name, "", _ABSENT) is not _ABSENT


def estimator_state(algo, arm: str) -> dict:
    """Size of the b history (published) and the b-episode state of estimators that have one (absent: None or
    empty)."""
    published = published_diagnostics(algo)
    return {
        "b_history_len": int(_published(published, "learning.emea_samples_b", arm)),
        "has_b_variant": has_internal(algo, "b_variant"),
        "b_variant": internal(algo, "b_variant", arm), "b_variant_x": internal(algo, "b_variant_x", arm),
        "b_windows_seen": internal(algo, "b_windows_seen", arm),
        "b_windows_dropped": internal(algo, "b_windows_dropped", arm),
        "b_held": len(internal(algo, "b_held", arm, [])),
        "b_episodes": [[float(k), int(v[0]), int(v[1])] for k, v in internal(algo, "b_episode_log", arm, {}).items()],
    }


class SmartPIProbes:
    """Read-only probes of the SmartPI handler (needs ``sim``, ``algo``, ``thermostat``)."""

    sim: "Simulation"
    thermostat: Any

    def _install_probes(self, algo) -> None:
        """Probes on a freshly built SmartPI; a read-only wrapper of its ``calculate`` (called by the handler and by
        VT's recalculation) records the row of each calculation."""
        self.recorder = recorder = self.sim.recorder
        self._arm = arm = self.sim.spec.arm
        for name, (path, required) in INTERNAL_PROBES.items():     # a missing required probe stops the run now
            if required:
                internal(algo, name, arm)
        recorder.set_calc_fields(CALC_FIELDS)
        recorder.probes["estimator_state"] = {"build": estimator_state(algo, arm)}
        self._b_windows: list[list[float]] = []
        recorder.probes["b_window_fields"] = list(B_WINDOW_FIELDS)
        recorder.probes["b_windows"] = self._b_windows
        self._wrap_learn_probe(algo)
        self._hourly: list[tuple] = []
        self._next_hour = 0.0
        self._service_rows: list[list] = []
        recorder.probes["service_calls"] = self._service_rows      # timed events of the cell: [t, service, data]
        self._stage_end_h: float | None = None
        self._values_kept_h: float | None = None
        self._response_model_h: float | None = None
        self._calibration_key: tuple | None = None
        self._calibrations: list[dict] = []
        self._calibration_rows: list[list] = []
        recorder.probes["calibration_changes"] = self._calibration_rows   # [t, state, result, pulses_done]
        inner_calculate = algo.calculate

        def calculate(*args, **kwargs):
            out = inner_calculate(*args, **kwargs)
            self._calc_row()
            return out

        algo.calculate = calculate

    def _wrap_learn_probe(self, algo) -> None:
        """Read-only probe of the estimator's ``learn`` (internal: SmartPI publishes no window event): the b windows
        it added or dropped, with their timing."""
        est, clock, rows, arm = algo.est, self.sim.clock, self._b_windows, self._arm
        inner_learn = est.learn

        def learn(*args, **kwargs):
            history = internal(algo, "b_history", arm)
            n0, ok0 = len(history), internal(algo, "b_ok_count", arm)
            dropped0 = internal(algo, "b_windows_dropped", arm, 0)
            out = inner_learn(*args, **kwargs)
            u = args[1] if len(args) > 1 else kwargs.get("u")
            if u is not None and float(u) < B_WINDOW_U_MAX:
                cut = internal(algo, "passive_cut", arm)
                mono = clock.monotonic()
                pw = kwargs.get("power_window")
                history = internal(algo, "b_history", arm)
                added = len(history) > n0 or internal(algo, "b_ok_count", arm) > ok0
                dropped = internal(algo, "b_windows_dropped", arm, 0) > dropped0
                if (added or dropped) and cut is not None:
                    rows.append([float(clock.t), float(mono - cut),
                                 float(history[-1]) if (added and history) else float("nan"),
                                 float(pw[0] - cut) if pw else float("nan"), float(pw[1] - cut) if pw else float("nan"),
                                 1.0 if added else 0.0, float(cut)])
            return out

        est.learn = learn

    def _calc_row(self) -> None:
        sim, algo, th, rec, arm = self.sim, self.algo, self.thermostat, self.recorder, self._arm
        d = published_diagnostics(algo)

        def p(path: str):
            return _published(d, path, arm)

        pub, target = th.pub_value, th.target
        rec.calc_row([
            float(sim.clock.t), float(sim.plant.air), _f(pub), _f(target), _f(p("control.kp")), _f(p("control.ki")),
            _f(p("temperature.integral_error")), _ratio(p("power.ff_percent")), _ratio(p("power.next_cycle_percent")),
            rec.code("integral_mode", str(p("temperature.integral_mode"))), _f(p("model.a")), _f(p("model.b")),
            _ratio(p("power.command_percent")), _ratio(p("power.p_percent")), float(bool(p("control.in_deadband"))),
            float(abs(_f(pub) - _f(target)) < float(internal(algo, "deadband_c", arm))) if pub is not None
            else float("nan"),
            float(th.hvac_mode != th.requested_mode),
            rec.code("integral_hold_source", str(p("temperature.integral_hold_source"))),
            rec.code("deadband_p_mode", str(p("feedforward.deadband_p_mode"))), float(p("learning.emea_samples_b")),
            float(internal(algo, "b_windows_seen", arm, -1)), float(internal(algo, "b_windows_dropped", arm, -1)),
            float(len(internal(algo, "b_held", arm, []))), float(p("learning.accepted_updates_b")),
            *self._start_values(d), *self._water_values(algo),
        ])

    @staticmethod
    def _water_values(algo) -> list[float]:
        """The heat output factor in force and the filtered water temperature, as published in ``live.water`` by the
        arm's own builder (NaN when the arm's SmartPI has no hot-water option)."""
        water = getattr(algo, "water", None)
        block = water.public() if water is not None and hasattr(water, "public") else {}
        return [_f(block.get("heat_output_factor")), _f(block.get("water_temperature"))]

    def _start_values(self, d: dict) -> list[float]:
        """The learning start, pulse, calibration and response model values of a calculation row (published), and
        the times of their first events."""
        rec, t, arm = self.recorder, float(self.sim.clock.t), self._arm
        start, model = _published(d, "learning.start", arm), d["model"]
        cal = {k: _published(d, f"calibration.{k}", arm) for k in CALIBRATION_KEYS}
        phase = _plain(_published(d, "control.phase", arm))
        lag = _emitter_lag_s(model)
        published = model.get("dead_time_s") is not None
        if self._stage_end_h is None and phase not in LEARNING_STAGE_PHASES:
            self._stage_end_h = t / HOUR_S
        if self._values_kept_h is None and start["values_kept"]:
            self._values_kept_h = t / HOUR_S
        if self._response_model_h is None and published:
            self._response_model_h = t / HOUR_S
        self._follow_calibration(t, cal, lag)
        return [
            rec.code("phase", phase), rec.code("start_pulse_step", str(start["pulse"])),
            rec.code("calibration_state", str(cal["state"])), float(start["pulses_done"]), float(cal["pulses_done"]),
            float(bool(start["values_kept"])), float(_published(d, "learning.emea_samples_a", arm)),
            _f(model.get("dead_time_s")), _f(model.get("response_time_constant_s")), lag, float(published),
        ]

    def _follow_calibration(self, t: float, cal: dict, lag: float) -> None:
        """Each change of the published calibration state, result or pulse count; one entry per calibration (from the
        calculation where its state leaves "idle" to the one where it is "idle" again)."""
        key = (str(cal["state"]), cal["result"], int(cal["pulses_done"]))
        if key == self._calibration_key:
            return
        self._calibration_key = key
        self._calibration_rows.append([t, key[0], key[1], key[2]])
        open_ = self._calibrations[-1] if self._calibrations and self._calibrations[-1]["end_s"] is None else None
        if key[0] != "idle" and open_ is None:
            self._calibrations.append({"start_s": t, "end_s": None, "automatic": bool(cal["automatic"]),
                                       "emitter_lag_at_start_s": None if lag != lag else lag})
        elif key[0] == "idle" and open_ is not None:
            open_.update(end_s=t, emitter_lag_at_end_s=None if lag != lag else lag,
                         **{k: cal[k] for k in CALIBRATION_KEYS if k != "state"})

    def _deadtimes(self, d: dict) -> tuple:
        """Dead times and their reliability, heat then cool: published for the active mode, internal otherwise."""
        model, algo, arm = d["model"], self.algo, self._arm
        out = []
        for slot in ("heat", "cool"):
            for suffix in ("s", "reliable"):
                key = f"deadtime_{slot}_{suffix}"
                out.append(model[key] if key in model else internal(algo, key, arm))
        return tuple(out)

    def after_control_step(self) -> None:
        """After each recalculation and each control (HVAC not off): the hourly learning row."""
        t = self.sim.clock.t
        if t < self._next_hour:
            return
        self._next_hour += HOUR_S
        d, arm = published_diagnostics(self.algo), self._arm
        heat_s, heat_ok, cool_s, cool_ok = self._deadtimes(d)
        self._hourly.append((round(t / HOUR_S, 3), _published(d, "model.a", arm), _published(d, "model.b", arm),
                             heat_s, cool_s, heat_ok, cool_ok, str(_published(d, "control.phase", arm))))

    def summary(self, a_true: float, b_true: float) -> dict:
        algo, arm = self.algo, self._arm
        d = published_diagnostics(algo)

        def p(path: str):
            return _published(d, path, arm)

        a, b = p("model.a"), p("model.b")
        heat_s, _heat_ok, cool_s, _cool_ok = self._deadtimes(d)
        self.recorder.probes["estimator_state"]["end"] = estimator_state(algo, arm)
        self._pulse_probe()
        self._calibration_probe()
        hourly = self._hourly
        stable = next((h for h in hourly if str(h[7]).endswith("STABLE")), None)

        def rel(x, truth):
            return None if x is None else x / truth - 1.0

        return {
            "final": {"a": _f(a), "b": _f(b), "integral": _f(p("temperature.integral_error")),
                      "kp": _f(p("control.kp")), "ki": _f(p("control.ki"))},
            "rel_a": rel(a, a_true), "rel_b": rel(b, b_true),
            "learn_ok_count_a": p("learning.accepted_updates_a"), "learn_ok_count_b": p("learning.accepted_updates_b"),
            "deadtime_heat_s": heat_s, "deadtime_cool_s": cool_s,
            "a_history_rel": [v / a_true - 1 for v in internal(algo, "a_history", arm)],
            "first_stable_h": None if stable is None else stable[0],
            "a_first_stable_rel": None if stable is None else stable[1] / a_true - 1,
            "last_hour_h": hourly[-1][0] if hourly else None,
            "response_lag_s": internal(algo, "response_lag_s", arm),
            "deadband_c": float(internal(algo, "deadband_c", arm)),
            "hourly_learning_fields": list(HOURLY_FIELDS),
            "hourly_learning": [list(h) for h in hourly],
            "learning_stage_end_h": self._stage_end_h,
            "values_kept_h": self._values_kept_h,
            "response_model_h": self._response_model_h,
            "start": {k: p("learning.start")[k] for k in START_KEYS},
            "response_model": {"dead_time_s": d["model"].get("dead_time_s"),
                               "response_time_constant_s": d["model"].get("response_time_constant_s"),
                               "emitter_lag_s": None if _emitter_lag_s(d["model"]) != _emitter_lag_s(d["model"])
                               else _emitter_lag_s(d["model"]),
                               "source": d["model"].get("response_source"),
                               "confidence": d["model"].get("response_confidence")},
            "calibration_end": {k: p(f"calibration.{k}") for k in CALIBRATION_KEYS},
        }

    def _pulse_probe(self) -> None:
        """The measurement pulses of the run (``record.probes.pulses``, columns ``PULSE_FIELDS``): the pulses ended and
        the one in progress at the end (``ended`` 0, its end the end of the run), in simulation seconds."""
        algo, arm, clock = self.algo, self._arm, self.sim.clock
        offset = clock.monotonic() - clock.t

        def t_of(x):
            return float("nan") if x is None else float(x) - offset

        pulses = list(internal(algo, "pulse_history", arm))
        current = internal(algo, "pulse_current", arm)
        rows, reasons = [], []
        for p, ended in [(x, True) for x in pulses] + ([(current, False)] if current else []):
            rows.append([t_of(p["start_s"]), t_of(p["end_s"]) if ended else float(clock.t), t_of(p["heat_start_s"]),
                         t_of(p["heat_end_s"]), float(bool(p["calibration"])), float(bool(p.get("forced", False))),
                         float(p["heat_start_s"] is not None), float(ended)])
            reasons.append(p.get("end_reason"))
        self.recorder.probes["pulse_fields"] = list(PULSE_FIELDS)
        self.recorder.probes["pulses"] = rows
        self.recorder.probes["pulse_end_reasons"] = reasons

    def _calibration_probe(self) -> None:
        """The calibrations of the run (``record.probes.calibrations``) and the outcome of the first calibration
        request (``record.probes.calibration``: request time, the calibration that started at it or after it, its end,
        result, pulses and what it corrected; None without a request)."""
        probes = self.recorder.probes
        probes["calibrations"] = self._calibrations
        requests = [r for r in self._service_rows if r[1] == "request_calibration"]
        if not requests:
            probes["calibration"] = None
            return
        t_req = float(requests[0][0])
        cal = next((c for c in self._calibrations if c["start_s"] >= t_req), None)
        applied = [] if cal is None or cal["end_s"] is None else [
            CORRECTED_NAMES.get(w, str(w)) for w in cal.get("corrected") or []]
        lag0, lag1 = (None, None) if cal is None else (cal.get("emitter_lag_at_start_s"), cal.get("emitter_lag_at_end_s"))
        if lag0 is not None and lag1 is not None and lag0 != lag1:
            applied.append("emitter_lag")
        probes["calibration"] = {
            "requested_s": t_req, "request_answer": requests[0][3] if len(requests[0]) > 3 else None,
            "started_s": None if cal is None else cal["start_s"],
            "finished_s": None if cal is None else cal["end_s"],
            "outcome": None if cal is None else cal.get("result"),
            "pulses": 0 if cal is None else int(cal.get("pulses_done") or 0),
            "applied": applied,
        }


def _hvac_modes() -> tuple:
    from custom_components.vtherm_smartpi.hvac_mode import (
        VThermHvacMode_COOL,
        VThermHvacMode_HEAT,
        VThermHvacMode_OFF,
    )

    return (VThermHvacMode_HEAT, VThermHvacMode_COOL, VThermHvacMode_OFF)


class SmartPIProductHandler(SmartPIProbes, ProductHandlerDriver):
    """The arm's SmartPI handler, created by the plugin factory and driven through the plugin contract."""

    def __init__(self, sim: "Simulation", spec: "RunSpec", options: dict) -> None:
        from custom_components.vtherm_smartpi import const as plugin_const
        from custom_components.vtherm_smartpi.factory import SmartPIHandlerFactory

        defaults = dict(plugin_const.DEFAULT_OPTIONS)
        config = dict(options["config"] or {})
        unknown = set(config) - set(defaults)
        if unknown:
            raise ValueError(f"unknown SmartPI plugin options {sorted(unknown)} (known: {sorted(defaults)})")
        if plugin_const.CONF_SMART_PI_LEARNING_START in config:
            raise ValueError("the learning start is set by the cell (start.learning_start), not by the plugin options")
        name = str(options["name"])
        self._water_option = options["water"]
        # VT's own configuration entry: the switch thermostat with the SmartPI proportional function. Its minimal
        # delays are those of the actuator (none).
        entry_infos = {
            "proportional_function": plugin_const.PROP_FUNCTION_SMART_PI,
            "cycle_min": spec.actuator.cycle_min,
            plugin_const.CONF_MINIMAL_ACTIVATION_DELAY: 0,
            plugin_const.CONF_MINIMAL_DEACTIVATION_DELAY: 0,
        }
        # The plugin's configuration entry for this thermostat: the bench's plugin options and the cell's start.
        plugin_entry = SimConfigEntry(
            domain=plugin_const.DOMAIN, data={plugin_const.CONF_TARGET_VTHERM: name},
            options={**config, plugin_const.CONF_SMART_PI_LEARNING_START: spec.start.learning_start,
                     **(water_entry_options(options["water"], plugin_const) if options["water"] else {})},
            title=name)
        position = options["home_position"]
        ProductHandlerDriver.__init__(
            self, sim, spec, factory=SmartPIHandlerFactory(), hvac_modes=_hvac_modes(), name=name,
            home_position=None if not position else (float(position[0]), float(position[1])),
            entry_infos=entry_infos, plugin_entries=[plugin_entry], module_prefixes=("custom_components.",),
            on_algorithm=self._install_probes)

    def call_service(self, service: str, data: dict) -> None:
        """A timed service call of the cell, as Home Assistant routes it: the plugin's service resolves the
        thermostat entity, which has no method of that name, and calls its algorithm handler's."""
        from ..simulation.clock import run_coroutine

        values = {**SERVICES[service], **data}
        row = [float(self.sim.clock.t), service, values]
        self._service_rows.append(row)
        if service == "request_calibration":
            run_coroutine(self.handler.service_force_smartpi_calibration())
            row.append(published_diagnostics(self.algo)["calibration"]["last_request"])
        else:  # pragma: no cover  (refused by the adapter's check)
            raise ValueError(f"unknown service '{service}'")

    def summary(self, a_true: float, b_true: float) -> dict:
        out = {**SmartPIProbes.summary(self, a_true, b_true), "runtime": self.runtime_summary()}
        if self._water_option is not None:
            # the published hot-water block at the end (mode, emitter, filtered water temperature, output factor)
            out["water"] = self.algo.water.public()
        return out


class SmartPIAdapter(AlgorithmAdapter):
    name = "smartpi"
    handlers = (HANDLER_PRODUCT,)
    services = SERVICES
    calc_states = {
        "guard_cut": ("integral_mode", "I:OVERRIDE(guard_cut)"),         # the integral is overridden by a guard cut
        "deadband_integral": ("integral_mode", "I:RUN(deadband)"),       # the integral runs inside the deadband
    }
    source_files = ("algorithms/smartpi.py",)
    import_check = ImportCheck(
        arm_package="custom_components.vtherm_smartpi",
        modules=(
            "custom_components.vtherm_smartpi.algo",
            "custom_components.vtherm_smartpi.handler",
            "custom_components.vtherm_smartpi.factory",
            "custom_components.vtherm_smartpi.smartpi",
        ),
    )

    def dependency_packages(self) -> dict[str, str]:
        return {"vtherm_api": "vtherm_api"}

    def options(self, given: dict | None, handler: str = HANDLER_PRODUCT) -> dict:
        if handler != HANDLER_PRODUCT:
            raise ValueError(f"the smartpi adapter has only the handler mode '{HANDLER_PRODUCT}' (got '{handler}')")
        given = dict(given or {})
        unknown = set(given) - set(OPTIONS)
        if unknown:
            raise ValueError(f"smartpi options {sorted(unknown)} are unknown (known: {sorted(OPTIONS)})")
        out = {**OPTIONS, **given}
        out["water"] = check_water_option(out["water"])
        return out

    def check_run(self, spec: "RunSpec") -> None:
        if self.options(spec.algorithm_options, spec.handler)["water"] is not None and spec.water is None:
            raise ValueError(f"cell {spec.cell}: the smartpi option water needs a water section in the cell")

    def create_handler(self, sim: "Simulation", spec: "RunSpec"):
        self.check_run(spec)
        return SmartPIProductHandler(sim, spec, self.options(spec.algorithm_options, spec.handler))


register(SmartPIAdapter())
