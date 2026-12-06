# VT TPI adapter: how the bench drives VT's TPI and auto-TPI

Module: `src/vtbench/algorithms/vt_tpi.py` (every private Versatile Thermostat name used by the bench lives there).
Description: `algorithm: vt_tpi`, `source: versatile_thermostat` (a clone of the VT repository in the machine
configuration), dependency `vtherm_api` (`import_root: src`). Checked against VT `f35632d` and `b4d8270`.

## Real product code

Everything of the arm's `custom_components/versatile_thermostat` that the TPI path runs: `TPIHandler`
(`prop_handler_tpi.py`: configuration reading, the algorithm and the learning manager it builds, the restore of
learned coefficients, the control with the learning feed, the coefficient synchronisation and the recalculation
after a change, the cycle start, the `set_auto_tpi_mode` service with its configuration entry write and event),
`TpiAlgorithm` (`prop_algo_tpi.py`), `AutoTpiManager` (`auto_tpi_manager.py`: cycle callbacks, Kext samples and their
weighted average, Kint windows, end of session, persistence, configuration writes, notifications, repair issues),
VT's `calculate_cycle_times`, `async_update_entry_without_reload` and `VersatileThermostatAPI` (built on the simulated
`hass` the first time the learning writes the configuration). The `vtherm_api` package of the dependency snapshot.

VT builds this handler itself (`ThermostatProp._init_algorithm_handler`: `TPIHandler(thermostat)`); the adapter does
the same, then drives it like a plugin handler (`product_handler.py`), in VT's order for a switch thermostat:
`init_algorithm()` (in `post_init`), `on_scheduler_ready(scheduler)` (`_bind_scheduler`), `async_added_to_hass()`,
VT's startup (indoor and outdoor values, `update_states`: positional recalculation, forced control,
`on_state_changed`; a recalculation), `async_startup()`. In the run: indoor report or outdoor change -> positional
`prop_algorithm.calculate(...)` then `async_control_heating(force=False)`; VT's periodic timer (every cycle) ->
`async_control_heating(timestamp)`; setpoint change -> `update_states` (a forced control: the running cycle is cut,
which the learning sees as a short cycle).

## Simulated

- The `ThermostatProp` runtime (`TpiThermostatRuntime` over the generic runtime of `simulation/vt_replica/runtime.py`):
  the TPI attributes the handler writes and reads (`tpi_coef_int`, `tpi_coef_ext`, thresholds, minimal delays,
  `prop_algorithm`, `_on_time_sec`, `_off_time_sec`), `entry_infos` (the configuration), `config_entry` (the entry
  whose id is the unique id, as VT), `proportional_function`, an outdoor sensor entity (always present: VT drops Kext
  without one), `is_removed` and `is_used_by_central_boiler` false, `recalculate()` (VT's positional calculation of
  the engine replica), inert window, safety and power managers, no heating failure manager. Attributes and state
  publication are not simulated (`update_custom_attributes` does nothing).
- The cycle scheduler: the replica of VT's switch scheduler (`vt_replica/cycle_scheduler.py`), with VT's order at a
  cycle start: end callbacks of the closed cycle, start callbacks (on and off seconds, realised on share, mode), the
  receipt, the switch. Minimal activation and deactivation delays are not reproduced: the adapter sets them to 0
  and refuses them as options.
- Home Assistant (`simulation/ha_standins.py`): as for SmartPI (clock, tasks, timers, Store, issues, bus) plus
  `config.units` in Celsius, `config.path()` (a folder that does not exist: the manager looks there for a file of an
  old version), `services.async_call` (recorded, nothing runs: the end-of-session notification),
  `config_entries.async_update_entry` (data replaced in memory, recorded, no reload: VT's own helper asks for none).
- VT's configuration: the bench's `config` keys, the TPI function, the actuator's cycle, minimal delays 0. Unknown
  keys are errors: the known keys are the values of the `CONF_*` constants of the arm's `const.py` (an option an arm
  does not have, such as `auto_tpi_kext_start_weight` on VT main, is refused for that arm). `tpi_coef_int` and
  `tpi_coef_ext` are required (VT has no default).

## Options and services

```yaml
algorithm: vt_tpi
algorithm_options:
  name: vtbench                       # thermostat name and unique id (default vtbench)
  config: {tpi_coef_int: 0.6, auto_tpi_mode: true, heater_heating_time: 5}
arms:
  weighted: {ref: <commit>, options: {config: {auto_tpi_kext_start_weight: 2}}}
cells:
  room_kext_x6:
    ...
    options: {config: {tpi_coef_ext: 0.0763}}                         # a starting Kext per cell
    events: [{at_h: 0, service: start_auto_tpi_learning, data: {reinitialise: true}}]
```

Services of the timed events (VT's `set_auto_tpi_mode` service on the thermostat, through
`service_set_auto_tpi_mode`): `start_auto_tpi_learning` (`reinitialise`, default true: the session restarts from the
configured coefficients) and `stop_auto_tpi_learning`. Auto-TPI must be enabled in the configuration
(`auto_tpi_mode: true`), as in VT.

## Probes

- per calculation (`calc.*`): `t, air, published, setpoint, outdoor, on_percent, kint, kext` (applied by the
  algorithm), `learning_active`, `kint_learned, kext_learned` (the manager's state for the current mode),
  `kint_windows, kext_samples` (its counters), `total_cycles`;
- `record.probes.cycle_ends`: after each cycle end, once the learning ran: time, realised power, session state,
  learned coefficients, counters, learning status (`cycle_end_fields`); `record.probes.service_calls`: the timed
  events applied;
- `record.algorithm`: `final` (applied, learned and configured coefficients, counters, status), `session` (start and
  end hours of the first session), `status_counts` (learning status of the cycle ends, without their numbers),
  `config_entry_writes` (`[t, entry, part, {key: value}]`), `product_service_calls`, `runtime` (tasks, store
  writes, bus events, issues), and `reference`.

## Reference coefficients (`record.algorithm.reference`)

- `kext`: steady loss conductance of the room divided by the heater power (`b / a` of the plant truth). With it the
  TPI command holds the setpoint without static error: at the setpoint the command is `Kext x (setpoint - outdoor)`,
  which equals the losses over the power. Exact for the one-node and two-node rooms of the catalog at steady state.
- `kint`: the fixed point of the arm's Kint rule, `1 / (a x T_cl)`, with `a` the heating rate of the air node at full
  power (C/h) and `T_cl` the arm's closed-loop time (`closed_loop_time_min` of the manager, from
  `heater_heating_time` and the cycle). The rule assumes a first-order room; in a two-node room the air also loses heat
  to the mass during a Kint window, so the learned Kint may settle away from this value: treat it as an order of
  magnitude, not a truth.

Metric for both: `coefficient_tracking` (`docs/evaluation.md`): settle time within +-20 %, min and max ratio, final
ratio, time-averaged |ratio - 1|. Regulation: `settled_regulation` with `deadband: <number>`, `stage_end: null`,
`integral_terms: false`, and `comfort_grid_b` with `cut_state: null` (TPI has no deadband, learning stage, integral or
guard cut).

## Identity check of an option's neutral value

Two arms of different trees that must run alike (for example an option at its neutral value against the commit
without the option) are compared with `vtbench diff-runs <run> <run> --ignore run --ignore arm --ignore spec.arm
--ignore spec.algorithm_options`: every trace array and every other record value must be equal bit for bit.
