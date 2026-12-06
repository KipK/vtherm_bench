"""SmartPI adapter. Every private SmartPI name used by the bench belongs in this module.

Two ways to drive an arm (``handler`` of the description):

- ``product`` (default): the arm's own handler (``vtherm_smartpi/handler.py``), created by the plugin factory
  (``factory.py``) with a simulated VT thermostat runtime and Home Assistant stand-ins
  (``algorithms/product_handler.py``). The plugin configuration is the product defaults, overridden by the plugin
  options given in ``algorithm_options.config`` and by the cell's learning start.
- ``legacy_bench_replica``: a replica of the handler as the old benches drove it (guard checks, ``calculate`` with the
  cycle boundary, the cycle start with its force rule, the recalculation timer and the cycle reset on resume), with
  SmartPI built by the bench. Kept to reproduce the old results bit for bit; the calls of the product handler it does
  not make are listed in ``docs/smartpi_adapter.md``.

Both modes record the same read-only probes: one row of named values per calculation, the b-window learning events,
the estimator state at build and at the end, an hourly learning row.
"""

from __future__ import annotations

import dataclasses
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
HANDLER_LEGACY = "legacy_bench_replica"
HANDLERS = (HANDLER_PRODUCT, HANDLER_LEGACY)

# Options of the bench description (``algorithm_options``) and their defaults, per handler mode.
COMMON_OPTIONS: dict[str, Any] = {
    "name": "vtbench",
    # Home position (latitude, longitude); None: unknown position. Product mode: the Home Assistant configuration.
    "home_position": None,
}
MODE_OPTIONS: dict[str, dict[str, Any]] = {
    # Plugin options (keys of the plugin's DEFAULT_OPTIONS) that replace the product defaults.
    HANDLER_PRODUCT: {"config": {}},
    # SmartPI constructor option; the product handler passes True, the old benches built SmartPI without it.
    HANDLER_LEGACY: {"room_model": False},
}

CALC_FIELDS = (
    "t", "air", "published", "setpoint", "kp", "ki", "integral", "u_ff", "on_percent", "integral_mode", "a", "b",
    "u_cmd", "u_p", "in_deadband", "in_core_band", "hvac_off", "integral_hold_source", "deadband_p_mode",
    "b_history_len", "b_windows_seen", "b_windows_dropped", "b_held", "b_ok_count",
)
B_WINDOW_FIELDS = ("t", "since_cut_s", "b_sample", "window_start_since_cut_s", "window_end_since_cut_s", "added",
                   "cut_monotonic")
HOURLY_FIELDS = ("t_h", "a", "b", "deadtime_heat_s", "deadtime_cool_s", "deadtime_heat_reliable",
                 "deadtime_cool_reliable", "phase")


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


def estimator_state(algo) -> dict:
    """Size of the b history and the b-episode state of estimators that have one (absent: None or empty)."""
    e = algo.est
    return {
        "b_history_len": len(e.b_meas_hist), "has_b_variant": hasattr(e, "b_variant"),
        "b_variant": getattr(e, "b_variant", None), "b_variant_x": getattr(e, "b_variant_x", None),
        "b_windows_seen": getattr(e, "b_win_seen", None), "b_windows_dropped": getattr(e, "b_win_dropped", None),
        "b_held": len(getattr(e, "_ep_held", [])),
        "b_episodes": [[float(k), int(v[0]), int(v[1])] for k, v in getattr(e, "b_episode_log", {}).items()],
    }


class SmartPIProbes:
    """Read-only probes shared by both handler modes (needs ``sim``, ``algo``, ``thermostat``)."""

    sim: "Simulation"
    thermostat: Any

    def _install_probes(self, algo, *, record_calculations: bool) -> None:
        """Probes on a freshly built SmartPI. ``record_calculations``: wrap ``calculate`` to record its row (product
        mode, where the handler calls it); the bench replica records the row itself."""
        self.recorder = recorder = self.sim.recorder
        recorder.set_calc_fields(CALC_FIELDS)
        recorder.probes["estimator_state"] = {"build": estimator_state(algo)}
        self._b_windows: list[list[float]] = []
        recorder.probes["b_window_fields"] = list(B_WINDOW_FIELDS)
        recorder.probes["b_windows"] = self._b_windows
        self._wrap_learn_probe(algo)
        self._hourly: list[tuple] = []
        self._next_hour = 0.0
        if record_calculations:
            inner_calculate = algo.calculate

            def calculate(*args, **kwargs):
                out = inner_calculate(*args, **kwargs)
                self._calc_row()
                return out

            algo.calculate = calculate

    def _wrap_learn_probe(self, algo) -> None:
        """Read-only probe of the estimator's ``learn``: the b windows it added or dropped, with their timing."""
        est, clock, rows = algo.est, self.sim.clock, self._b_windows
        inner_learn = est.learn

        def learn(*args, **kwargs):
            n0, ok0, dropped0 = len(est.b_meas_hist), est.learn_ok_count_b, getattr(est, "b_win_dropped", 0)
            out = inner_learn(*args, **kwargs)
            u = args[1] if len(args) > 1 else kwargs.get("u")
            if u is not None and float(u) < B_WINDOW_U_MAX:
                steps = getattr(getattr(algo, "learn_win", None), "_steps", None)
                cut = getattr(steps, "_off_start", None)
                mono = clock.monotonic()
                pw = kwargs.get("power_window")
                added = len(est.b_meas_hist) > n0 or est.learn_ok_count_b > ok0
                dropped = getattr(est, "b_win_dropped", 0) > dropped0
                if (added or dropped) and cut is not None:
                    rows.append([float(clock.t), float(mono - cut),
                                 float(est.b_meas_hist[-1]) if (added and est.b_meas_hist) else float("nan"),
                                 float(pw[0] - cut) if pw else float("nan"), float(pw[1] - cut) if pw else float("nan"),
                                 1.0 if added else 0.0, float(cut)])
            return out

        est.learn = learn

    def _calc_row(self) -> None:
        sim, algo, th, rec = self.sim, self.algo, self.thermostat, self.recorder
        ctl, est = algo.ctl, algo.est
        pub, target = th.pub_value, th.target
        rec.calc_row([
            float(sim.clock.t), float(sim.plant.air), _f(pub), _f(target), _f(algo.Kp), _f(algo.Ki), _f(ctl.integral),
            _f(ctl.u_ff), _f(algo.on_percent), rec.code("integral_mode", str(algo.last_i_mode)), _f(est.a), _f(est.b),
            _f(getattr(ctl, "u_cmd", None)), _f(getattr(ctl, "u_p", None)), float(bool(algo.deadband_mgr.in_deadband)),
            float(abs(_f(pub) - _f(target)) < float(algo.deadband_c)) if pub is not None else float("nan"),
            float(th.hvac_mode != th.requested_mode), rec.code("integral_hold_source", str(ctl.last_integral_hold_source)),
            rec.code("deadband_p_mode", str(ctl.deadband_p_mode)), float(len(est.b_meas_hist)),
            float(getattr(est, "b_win_seen", -1)), float(getattr(est, "b_win_dropped", -1)),
            float(len(getattr(est, "_ep_held", []))), float(est.learn_ok_count_b),
        ])

    def after_control_step(self) -> None:
        """After each recalculation and each control (HVAC not off): the hourly learning row."""
        t = self.sim.clock.t
        if t < self._next_hour:
            return
        self._next_hour += HOUR_S
        algo = self.algo
        dt = algo.dt_est
        self._hourly.append((round(t / HOUR_S, 3), algo.est.a, algo.est.b, dt.deadtime_heat_s, dt.deadtime_cool_s,
                             dt.deadtime_heat_reliable, dt.deadtime_cool_reliable, str(algo.phase)))

    def summary(self, a_true: float, b_true: float) -> dict:
        algo = self.algo
        est, dt, lw = algo.est, algo.dt_est, algo.learn_win
        self.recorder.probes["estimator_state"]["end"] = estimator_state(algo)
        hourly = self._hourly
        stable = next((h for h in hourly if str(h[7]).endswith("STABLE")), None)

        def rel(x, truth):
            return None if x is None else x / truth - 1.0

        return {
            "final": {"a": _f(est.a), "b": _f(est.b), "integral": _f(algo.ctl.integral),
                      "kp": float(algo.Kp), "ki": float(algo.Ki)},
            "rel_a": rel(est.a, a_true), "rel_b": rel(est.b, b_true),
            "learn_ok_count_a": est.learn_ok_count_a, "learn_ok_count_b": est.learn_ok_count_b,
            "deadtime_heat_s": dt.deadtime_heat_s, "deadtime_cool_s": dt.deadtime_cool_s,
            "a_history_rel": [v / a_true - 1 for v in est.a_meas_hist],
            "first_stable_h": None if stable is None else stable[0],
            "a_first_stable_rel": None if stable is None else stable[1] / a_true - 1,
            "last_hour_h": hourly[-1][0] if hourly else None,
            "response_lag_s": lw.response_lag.lag_s if hasattr(lw, "response_lag") else None,
            "deadband_c": float(algo.deadband_c),
            "hourly_learning_fields": list(HOURLY_FIELDS),
            "hourly_learning": [list(h) for h in hourly],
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
            options={**config, plugin_const.CONF_SMART_PI_LEARNING_START: spec.start.learning_start},
            title=name)
        position = options["home_position"]
        ProductHandlerDriver.__init__(
            self, sim, spec, factory=SmartPIHandlerFactory(), hvac_modes=_hvac_modes(), name=name,
            home_position=None if not position else (float(position[0]), float(position[1])),
            entry_infos=entry_infos, plugin_entries=[plugin_entry], module_prefixes=("custom_components.",),
            on_algorithm=lambda algo: self._install_probes(algo, record_calculations=True))

    def summary(self, a_true: float, b_true: float) -> dict:
        return {**SmartPIProbes.summary(self, a_true, b_true), "runtime": self.runtime_summary()}


class SmartPIBenchReplicaHandler(SmartPIProbes):
    """SmartPI built for one run by the bench, driven by a replica of the SmartPI handler (old benches)."""

    def __init__(self, sim: "Simulation", spec: "RunSpec", options: dict) -> None:
        from custom_components.vtherm_smartpi import const as plugin_const
        from custom_components.vtherm_smartpi.algo import SmartPI
        from custom_components.vtherm_smartpi.smartpi import valve_curve
        from custom_components.vtherm_smartpi.smartpi.const import SMARTPI_RECALC_INTERVAL_SEC, SmartPIPhase
        from custom_components.vtherm_smartpi.smartpi.guards import GuardAction

        from ..simulation.event_queue import Priority

        self.sim = sim
        self.options = options
        self.hvac_modes = _hvac_modes()
        self._off = self.hvac_modes[2]
        self._phase = SmartPIPhase
        self._guard = GuardAction
        self._timer_priority = Priority.ALGORITHM_TIMER
        self._recalc_interval_s = SMARTPI_RECALC_INTERVAL_SEC
        if plugin_const.DEFAULT_SMART_PI_ALLOW_PWM_CYCLE_FORCE:
            raise NotImplementedError("the PWM cycle force option is not reproduced")
        # Valve curve parameters of the configuration defaults (the curve is off: switch actuator).
        curve_kw = dict(min_valve=float(plugin_const.DEFAULT_MIN_VALVE), knee_valve=float(plugin_const.DEFAULT_KNEE_VALVE),
                        max_valve=float(plugin_const.DEFAULT_MAX_VALVE))
        if "knee_demand" in {f.name for f in dataclasses.fields(valve_curve.ValveCurveParams)}:
            curve_kw["knee_demand"] = float(getattr(plugin_const, "DEFAULT_KNEE_DEMAND",
                                                    getattr(valve_curve, "VALVE_KNEE_DEMAND", None)))
        params = valve_curve.ValveCurveParams(**curve_kw)
        build_kw = dict(
            hass=None,
            cycle_min=spec.actuator.cycle_min,
            minimal_activation_delay=0,
            minimal_deactivation_delay=0,
            name=str(options["name"]),
            max_on_percent=None,
            deadband_c=plugin_const.DEFAULT_SMART_PI_DEADBAND,
            hysteresis_on=plugin_const.DEFAULT_SMART_PI_HYSTERESIS_ON,
            hysteresis_off=plugin_const.DEFAULT_SMART_PI_HYSTERESIS_OFF,
            enable_valve_linearization=False,
            valve_curve_params=params,
            learning_start=spec.start.learning_start,
        )
        if options["room_model"]:
            build_kw["room_model"] = True
        self.algo = algo = SmartPI(**build_kw)
        algo.configure_valve_linearization(False, params, valve_mode=False)
        position = options["home_position"]
        model_reading = getattr(getattr(algo, "_start", None), "model_reading", None)
        if position and model_reading is not None and hasattr(model_reading, "set_position"):
            model_reading.set_position(float(position[0]), float(position[1]))
        self._install_probes(algo, record_calculations=False)
        # handler state
        self.thermostat = None
        self.scheduler = None
        self.timer_active = False
        self.timer_gen = 0
        self.last_on_percent = 0.0

    # -- wiring ----------------------------------------------------------------------------------------------------
    def attach(self, thermostat, scheduler) -> None:
        """``handler.on_scheduler_ready``: the receipts go to SmartPI, then the cycle end."""
        self.thermostat, self.scheduler = thermostat, scheduler
        scheduler.register_command_receipt_callback(lambda receipt: self.algo.on_command_receipt(receipt))
        scheduler.register_cycle_end_callback(lambda **kw: self.algo.on_cycle_completed(**kw))

    def startup(self) -> None:
        """``handler.async_startup``: the recalculation timer starts."""
        self.on_state_changed()

    # -- calculation -----------------------------------------------------------------------------------------------
    def calculate(self, *args, **kwargs):
        algo = self.algo
        out = algo.calculate(*args, **kwargs)
        start = getattr(algo, "_start", None)
        for reader in (getattr(start, "reading", None), getattr(start, "model_reading", None)):
            if hasattr(reader, "run_queued_sync"):
                # No executor in the simulation: the fit queued by this calculation runs now; the next calculation
                # applies its result.
                reader.run_queued_sync()
        self._calc_row()
        return out

    # -- handler ---------------------------------------------------------------------------------------------------
    def _on_off_command(self) -> bool:
        """Whether the command is applied as an on/off state (the replica reads the algorithm's own property)."""
        algo = self.algo
        if hasattr(type(algo), "command_is_on_off"):
            return algo.command_is_on_off
        return algo.phase == self._phase.HYSTERESIS

    def control_heating(self, force: bool = False, timestamp=None) -> None:
        algo, th, sched, sim = self.algo, self.thermostat, self.scheduler, self.sim
        if force and sched.running:
            algo._last_restart_reason = "external_force"
            sched.cancel()
            force = False
        th.slope.check_age(th.ema_value, sim.clock.time())
        cur = th.pub_value
        is_cal = algo.phase == self._phase.CALIBRATION
        is_boot = self._on_off_command()
        cut = algo.guards.check_guard_cut(
            current_temp=cur, target_temp=th.target, near_band_above=algo.deadband_mgr.near_band_above_deg,
            is_device_active=th.device_active(), hvac_mode=th.hvac_mode, is_calibration=is_cal, is_bootstrap=is_boot,
        )
        if cut == self._guard.CUT_TRIGGER:
            algo._last_restart_reason = "guard_cut"
            force = True
            sim.counters["guard_cut"] += 1
        kick = algo.guards.check_guard_kick(
            current_temp=cur, target_temp=th.target, near_band_below=algo.deadband_mgr.near_band_below_deg,
            in_near_band=algo.in_near_band, on_percent=algo.calculated_on_percent, hvac_mode=th.hvac_mode,
            is_calibration=is_cal, is_bootstrap=is_boot,
        )
        if kick == self._guard.KICK_TRIGGER:
            algo._last_restart_reason = "guard_kick"
            force = True
            sim.counters["guard_kick"] += 1
        cycle_boundary = force or not sched.running
        self.calculate(
            target_temp=th.target, current_temp=cur, ext_current_temp=th.ext_value,
            slope=th.slope.last_slope, hvac_mode=th.hvac_mode, power_shedding=False,
            cycle_boundary=cycle_boundary, off_reason=None, temperature_measure_id=th.pub_id,
        )
        if th.hvac_mode == self._off:
            if th.device_active():
                th.device_turn_off()
            elif sched.running:
                sched.cancel()
            return
        on_percent = algo.on_percent
        changed = abs(on_percent - self.last_on_percent) > 0.001
        self.last_on_percent = on_percent
        phase = algo.phase
        force_cycle = force or phase == self._phase.CALIBRATION or (self._on_off_command() and changed)
        sched.start_cycle(th.hvac_mode, on_percent, force_cycle)
        self.after_control_step()

    def on_state_changed(self) -> None:
        heat, cool, _off = self.hvac_modes
        if self.thermostat.hvac_mode in (heat, cool):
            if not self.timer_active:
                self.timer_active = True
                self.timer_gen += 1
                self.sim.queue.push(self.sim.clock.t + self._recalc_interval_s, self._timer_priority,
                                    "algorithm_timer", self.timer_gen)
                self.algo.reset_cycle_state()
        else:
            self.timer_active = False
            self.timer_gen += 1

    def on_timer(self, t: float, gen: int) -> None:
        if self.timer_active and gen == self.timer_gen:
            self.control_heating(force=False)
            self.sim.queue.push(t + self._recalc_interval_s, self._timer_priority, "algorithm_timer", self.timer_gen)


class SmartPIAdapter(AlgorithmAdapter):
    name = "smartpi"
    handlers = HANDLERS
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
        if handler not in HANDLERS:
            raise ValueError(f"unknown handler mode '{handler}' (known: {list(HANDLERS)})")
        defaults = {**COMMON_OPTIONS, **MODE_OPTIONS[handler]}
        given = dict(given or {})
        unknown = set(given) - set(defaults)
        if unknown:
            raise ValueError(f"smartpi options {sorted(unknown)} do not apply to the handler mode '{handler}' "
                             f"(known: {sorted(defaults)})")
        return {**defaults, **given}

    def create_handler(self, sim: "Simulation", spec: "RunSpec"):
        options = self.options(spec.algorithm_options, spec.handler)
        if spec.handler == HANDLER_LEGACY:
            return SmartPIBenchReplicaHandler(sim, spec, options)
        return SmartPIProductHandler(sim, spec, options)


register(SmartPIAdapter())
