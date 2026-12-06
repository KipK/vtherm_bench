"""VT TPI adapter: Versatile Thermostat's built-in TPI regulation and its auto-TPI learning (Kint, Kext).

Every private name of Versatile Thermostat used by the bench belongs in this module. Arms are trees of the
``versatile_thermostat`` repository (``custom_components/versatile_thermostat``).

TPI is not a ``vtherm_api`` plugin: VT builds ``TPIHandler(thermostat)`` itself (``ThermostatProp`` with the ``tpi``
proportional function). The adapter does the same with the arm's own ``TPIHandler`` (which builds the arm's
``TpiAlgorithm`` and ``AutoTpiManager``) and a simulated ``ThermostatProp`` runtime, then drives it through the same
driver as a plugin handler (``product_handler.py``), in VT's order: ``init_algorithm``, ``on_scheduler_ready``,
``async_added_to_hass``, VT's startup, ``async_startup``; in the run, VT's positional recalculation, its controls
(``control_heating``) and the cycle start and end callbacks of the scheduler replica.

Options (``algorithm_options``, arm ``options``, cell ``options``): ``name`` (thermostat name and unique id, default
``vtbench``) and ``config``: VT configuration keys (the values of the ``CONF_*`` constants of the arm's ``const.py``),
for example ``tpi_coef_int``, ``tpi_coef_ext`` (both required), ``tpi_threshold_low``, ``tpi_threshold_high``,
``auto_tpi_mode``, ``heater_heating_time``, ``auto_tpi_continuous_kext``, ``auto_tpi_kext_start_weight`` (arms that
have it). The proportional function, the cycle and the minimal delays belong to the actuator: they are not options.

Services of the timed events: ``start_auto_tpi_learning`` (data ``reinitialise``, default true) and
``stop_auto_tpi_learning``: VT's ``set_auto_tpi_mode`` service on the thermostat.

Probes (read only): one row per calculation (applied and learned coefficients, counters, session state), one row per
cycle end after the learning callbacks (learning status), the configuration entry writes, the service calls of the
product, and reference coefficients of the plant (``docs/vt_tpi_adapter.md``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .base import AlgorithmAdapter, ImportCheck, register
from .product_handler import ProductHandlerDriver
from ..simulation.ha_standins import SimConfigEntry
from ..simulation.vt_replica.runtime import ThermostatRuntime

if TYPE_CHECKING:  # pragma: no cover
    from ..simulation.run import Simulation
    from ..simulation.spec import RunSpec

VT_PACKAGE = "custom_components.versatile_thermostat"
HANDLER_PRODUCT = "product"

OPTIONS: dict[str, Any] = {"name": "vtbench", "config": {}}
REQUIRED_CONFIG = ("tpi_coef_int", "tpi_coef_ext")
# VT configuration keys the bench sets from the cell (actuator) and the adapter; never options.
OWNED_CONFIG = ("proportional_function", "cycle_min", "minimal_activation_delay", "minimal_deactivation_delay")
# The outdoor sensor of the thermostat (always simulated): VT drops Kext when a TPI thermostat has none.
OUTDOOR_SENSOR_ENTITY = "sensor.outdoor_temperature"

SERVICES: dict[str, dict[str, Any]] = {
    "start_auto_tpi_learning": {"reinitialise": True},
    "stop_auto_tpi_learning": {},
}

CALC_FIELDS = (
    "t", "air", "published", "setpoint", "outdoor", "on_percent", "kint", "kext", "learning_active",
    "kint_learned", "kext_learned", "kint_windows", "kext_samples", "total_cycles",
)
CYCLE_END_FIELDS = ("t", "realised_power", "learning_active", "kint_learned", "kext_learned", "kint_windows",
                    "kext_samples", "status")


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


def _status_kind(status: Any) -> str:
    """Learning status without its numbers (``no_learning_possible(progress=...)`` -> ``no_learning_possible``)."""
    return str(status).split("(")[0]


class TpiThermostatRuntime(ThermostatRuntime):
    """The ``ThermostatProp`` attributes that VT's TPI handler and auto-TPI manager read or write, over the generic
    simulated runtime (``vt_replica/runtime.py``). Names follow ``base_thermostat.py`` and ``thermostat_prop.py``."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Written by the handler from the configuration (init_algorithm) and from the learning.
        self.tpi_coef_int: float | None = None
        self.tpi_coef_ext: float | None = None
        self.tpi_threshold_low = 0.0
        self.tpi_threshold_high = 0.0
        # Cycle times published by the handler and the scheduler (diagnostic attributes in VT).
        self._on_time_sec = 0
        self._off_time_sec = int(self.cycle_min * 60)
        self.is_removed = False
        self.is_used_by_central_boiler = False

    @property
    def proportional_function(self) -> str | None:
        return self._entry_infos.get("proportional_function")

    @property
    def ext_temp_sensor_entity_id(self) -> str:
        return OUTDOOR_SENSOR_ENTITY

    @property
    def config_entry(self):
        """VT ``BaseThermostat.config_entry``: the entry whose id is the thermostat's unique id."""
        return self.hass.config_entries.async_get_entry(self.unique_id)

    def recalculate(self, force: bool = False) -> None:
        """VT ``ThermostatProp.recalculate``: the positional calculation (engine replica)."""
        self._th.recalculate()


class _BuiltinHandlerFactory:
    """VT builds its TPI handler itself (``ThermostatProp._init_algorithm_handler``): ``TPIHandler(thermostat)``."""

    def __init__(self, handler_class) -> None:
        self._handler_class = handler_class

    def create(self, thermostat):
        return self._handler_class(thermostat)


def _vt_config_keys(vt_const) -> set[str]:
    return {v for k, v in vars(vt_const).items() if k.startswith("CONF_") and isinstance(v, str)}


def _hvac_modes() -> tuple:
    from custom_components.versatile_thermostat.vtherm_hvac_mode import (
        VThermHvacMode_COOL,
        VThermHvacMode_HEAT,
        VThermHvacMode_OFF,
    )

    return (VThermHvacMode_HEAT, VThermHvacMode_COOL, VThermHvacMode_OFF)


class VtTpiHandler(ProductHandlerDriver):
    """The arm's TPI handler, built as VT builds it, driven as VT drives it."""

    def __init__(self, sim: "Simulation", spec: "RunSpec", options: dict) -> None:
        from custom_components.versatile_thermostat import const as vt_const
        from custom_components.versatile_thermostat.prop_handler_tpi import TPIHandler

        config = dict(options["config"] or {})
        unknown = set(config) - _vt_config_keys(vt_const)
        if unknown:
            raise ValueError(f"unknown VT configuration keys {sorted(unknown)} for this arm (keys: the values of the "
                             f"CONF_* constants of its const.py)")
        owned = sorted(set(config) & set(OWNED_CONFIG))
        if owned:
            raise ValueError(f"VT configuration keys {owned} are set by the cell's actuator, not by the options")
        missing = [k for k in REQUIRED_CONFIG if k not in config]
        if missing:
            raise ValueError(f"VT configuration keys {missing} are required (no default in VT)")
        name = str(options["name"])
        # VT's configuration of the thermostat: the bench's keys, the TPI function, the actuator's cycle, no minimal
        # delays (the scheduler replica does not reproduce VT's minimal delay handling).
        cycle_min = spec.actuator.cycle_min
        entry_infos = {
            vt_const.CONF_NAME: name,
            **config,
            vt_const.CONF_PROP_FUNCTION: vt_const.PROPORTIONAL_FUNCTION_TPI,
            vt_const.CONF_CYCLE_MIN: int(cycle_min) if float(cycle_min).is_integer() else cycle_min,
            vt_const.CONF_MINIMAL_ACTIVATION_DELAY: 0,
            vt_const.CONF_MINIMAL_DEACTIVATION_DELAY: 0,
        }
        # VT's config entry of the thermostat: its id is the thermostat's unique id.
        vt_entry = SimConfigEntry(domain=vt_const.DOMAIN, data=dict(entry_infos), unique_id=name, entry_id=name,
                                  title=name)
        ProductHandlerDriver.__init__(
            self, sim, spec, factory=_BuiltinHandlerFactory(TPIHandler), hvac_modes=_hvac_modes(), name=name,
            home_position=None, entry_infos=entry_infos, plugin_entries=[vt_entry],
            module_prefixes=("custom_components.",), on_algorithm=self._install_probes,
            runtime_class=TpiThermostatRuntime)
        self._cycle_end_rows: list[list] = []
        self._service_rows: list[list] = []

    # -- probes ----------------------------------------------------------------------------------------------------
    @property
    def manager(self):
        return self.handler.auto_tpi_manager

    def _learned(self) -> tuple[float, float, float, float]:
        """Learned Kint and Kext (user unit), Kint windows and Kext samples of the manager, for its current mode."""
        m = self.manager
        if m is None:
            return (float("nan"),) * 4
        st, unit = m.state, getattr(m, "_unit_factor", 1.0)
        cool = getattr(m, "_current_hvac_mode", "heat") == "cool"
        kint = st.coeff_indoor_cool if cool else st.coeff_indoor_heat
        kext = st.coeff_outdoor_cool if cool else st.coeff_outdoor_heat
        return _f(kint) / unit, _f(kext) / unit, _f(m.int_cycles), _f(m.ext_cycles)

    def _install_probes(self, algo) -> None:
        self.recorder = recorder = self.sim.recorder
        recorder.set_calc_fields(CALC_FIELDS)
        recorder.probes["cycle_end_fields"] = list(CYCLE_END_FIELDS)
        recorder.probes["cycle_ends"] = self._cycle_end_rows
        recorder.probes["service_calls"] = self._service_rows      # timed events of the cell: [t, service, data]
        inner_calculate = algo.calculate

        def calculate(*args, **kwargs):
            out = inner_calculate(*args, **kwargs)
            self._calc_row()
            return out

        algo.calculate = calculate

    def _calc_row(self) -> None:
        sim, algo, th, m = self.sim, self.algo, self.thermostat, self.manager
        kint_l, kext_l, windows, samples = self._learned()
        self.recorder.calc_row([
            float(sim.clock.t), float(sim.plant.air), _f(th.pub_value), _f(th.target), _f(th.ext_value),
            _f(algo.on_percent), _f(algo.tpi_coef_int), _f(algo.tpi_coef_ext),
            float(bool(m is not None and m.learning_active)), kint_l, kext_l, windows, samples,
            _f(m.state.total_cycles) if m is not None else float("nan"),
        ])

    def after_scheduler_ready(self) -> None:
        """After the handler's own cycle end callback (the learning), a read-only row of the learning state."""

        async def on_cycle_end(e_eff=None, **_kw):
            m = self.manager
            kint_l, kext_l, windows, samples = self._learned()
            self._cycle_end_rows.append([
                float(self.sim.clock.t), _f(e_eff), bool(m is not None and m.learning_active), kint_l, kext_l,
                windows, samples, None if m is None else str(m.state.last_learning_status)])

        self.runtime.cycle_scheduler.register_cycle_end_callback(on_cycle_end)

    # -- services --------------------------------------------------------------------------------------------------
    def call_service(self, service: str, data: dict) -> None:
        from ..simulation.clock import run_coroutine

        values = {**SERVICES[service], **data}
        self._service_rows.append([float(self.sim.clock.t), service, values])
        if service == "start_auto_tpi_learning":
            run_coroutine(self.handler.service_set_auto_tpi_mode(auto_tpi_mode=True,
                                                                 reinitialise=bool(values["reinitialise"])))
        elif service == "stop_auto_tpi_learning":
            run_coroutine(self.handler.service_set_auto_tpi_mode(auto_tpi_mode=False))
        else:  # pragma: no cover  (refused by the adapter's check)
            raise ValueError(f"unknown service '{service}'")

    # -- summary ---------------------------------------------------------------------------------------------------
    def _session(self) -> dict:
        """Learning session(s) seen on the calculation rows: first start and the first end after it (hours)."""
        rows = self.recorder.calc_rows
        i_active = CALC_FIELDS.index("learning_active")
        start = end = None
        for row in rows:
            if start is None and row[i_active] > 0.5:
                start = row[0] / 3600.0
            elif start is not None and row[i_active] < 0.5:
                end = row[0] / 3600.0
                break
        return {"start_h": start, "end_h": end}

    def summary(self, a_true: float, b_true: float) -> dict:
        algo, m = self.algo, self.manager
        kint_l, kext_l, windows, samples = self._learned()
        t_cl_min = float(m.closed_loop_time_min) if m is not None and hasattr(m, "closed_loop_time_min") else None
        a_per_h = abs(float(a_true)) * 60.0
        status_counts: dict[str, int] = {}
        for row in self._cycle_end_rows:
            kind = _status_kind(row[-1])
            status_counts[kind] = status_counts.get(kind, 0) + 1
        writes = [u for u in self.hass.config_entries.updates]
        return {
            "final": {
                "kint": _f(algo.tpi_coef_int), "kext": _f(algo.tpi_coef_ext),
                "kint_learned": kint_l, "kext_learned": kext_l, "kint_windows": windows, "kext_samples": samples,
                "learning_active": bool(m is not None and m.learning_active),
                "status": None if m is None else str(m.state.last_learning_status),
                "total_cycles": None if m is None else int(m.state.total_cycles),
                "config_tpi_coef_int": self._config_value("tpi_coef_int"),
                "config_tpi_coef_ext": self._config_value("tpi_coef_ext"),
            },
            "session": self._session(),
            "reference": {
                # Kext that holds the setpoint without static error: steady loss conductance / heater power.
                "kext": abs(float(b_true) / float(a_true)),
                # Fixed point of the arm's Kint rule (gap closed in T_cl) for the air node at full power.
                "kint": (1.0 / (a_per_h * t_cl_min / 60.0)) if t_cl_min else None,
                "closed_loop_time_min": t_cl_min,
                "a_per_h": a_per_h,
            },
            "status_counts": dict(sorted(status_counts.items())),
            "config_entry_writes": writes,
            "product_service_calls": self.hass.services.calls,
            "runtime": self.runtime_summary(),
        }

    def _config_value(self, key: str):
        entry = self.hass.config_entries.async_get_entry(self._name)
        value = None if entry is None else entry.data.get(key)
        return None if value is None else float(value)


class VtTpiAdapter(AlgorithmAdapter):
    name = "vt_tpi"
    handlers = (HANDLER_PRODUCT,)
    services = SERVICES
    calc_states: dict = {}
    source_files = ("algorithms/vt_tpi.py",)
    import_check = ImportCheck(
        arm_package=VT_PACKAGE,
        modules=(
            f"{VT_PACKAGE}.const",
            f"{VT_PACKAGE}.prop_algo_tpi",
            f"{VT_PACKAGE}.prop_handler_tpi",
            f"{VT_PACKAGE}.auto_tpi_manager",
        ),
    )

    def dependency_packages(self) -> dict[str, str]:
        return {"vtherm_api": "vtherm_api"}

    def options(self, given: dict | None, handler: str = HANDLER_PRODUCT) -> dict:
        if handler != HANDLER_PRODUCT:
            raise ValueError(f"the vt_tpi adapter has only the handler mode '{HANDLER_PRODUCT}' (got '{handler}')")
        given = dict(given or {})
        unknown = set(given) - set(OPTIONS)
        if unknown:
            raise ValueError(f"vt_tpi options {sorted(unknown)} are unknown (known: {sorted(OPTIONS)})")
        out = {**OPTIONS, **given}
        if not isinstance(out["config"], dict):
            raise ValueError("vt_tpi option config: expected a mapping of VT configuration keys")
        return out

    def create_handler(self, sim: "Simulation", spec: "RunSpec"):
        return VtTpiHandler(sim, spec, self.options(spec.algorithm_options, spec.handler))


register(VtTpiAdapter())
