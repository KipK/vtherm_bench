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
the same, then drives it like a plugin handler (`product_handler.py`), in VT's order for a thermostat over a switch
or over a valve:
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
  and refuses them as options. With a valve actuator: VT's valve thermostat and valve scheduler path
  (`vt_replica/valve.py`, `ValveCycleScheduler`): the TPI command is retained as a whole percent by the valve
  command filter and applied at once, also inside the running master cycle, whose window the learning callbacks keep;
  the realised power of a cycle is the time-weighted opening. VT's TPI handler and auto-TPI learning have no valve
  specific code: they run unchanged on this path.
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
  kint_window_observer: false         # true: observe VT's Kint windows with Kint held (used by vtbench reference)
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

Public names only: the handler's coefficient properties (`tpi_coef_int`, `tpi_coef_ext`: the coefficients applied,
kept equal to the algorithm's by the handler), the auto-TPI manager's public properties (`learning_active`,
`int_cycles`, `ext_cycles`, `closed_loop_time_min`) and its public `state` (the record VT publishes as the
`auto_tpi_learning` attribute), read for the thermostat's mode; the simulated Home Assistant is metric, so the values
are in the user unit. Only the Kint window observer reads private window state of its own manager
(`_kint_window_start`, `_current_temp_in`, `_current_target_temp`): VT publishes no window event.

- with `kint_window_observer: true` (reference runs): `record.probes.kint_windows` (one row per window the observer
  closed, fields in `kint_window_fields`) and `record.algorithm.kint_window_observer` (its session state, Kint, counts);
- per calculation (`calc.*`): `t, air, published, setpoint, outdoor, on_percent, kint, kext` (applied:
  the handler's properties), `learning_active`, `kint_learned, kext_learned` (the manager's state for the current mode),
  `kint_windows, kext_samples` (its counters), `total_cycles`;
- `record.probes.cycle_ends`: after each cycle end, once the learning ran: time, realised power, session state,
  learned coefficients, counters, learning status (`cycle_end_fields`); `record.probes.service_calls`: the timed
  events applied;
- `record.algorithm`: `final` (applied, learned and configured coefficients, counters, status), `session` (start and
  end hours of the first session), `status_counts` (learning status of the cycle ends, without their numbers),
  `config_entry_writes` (`[t, entry, part, {key: value}]`), `product_service_calls`, `runtime` (tasks, store
  writes, bus events, issues), and `reference`.

## Reference coefficients

Recorded by every run (`record.algorithm.reference`):

- `kext`: steady loss conductance of the room divided by the heater power (`b / a` of the plant truth). With it the
  TPI command holds the setpoint without static error: at the setpoint the command is `Kext x (setpoint - outdoor)`,
  which equals the losses over the power. Exact for the one-node and two-node rooms of the catalog at steady state.
- `kint`: the analytic fixed point of the arm's Kint rule, `1 / (a x T_cl)`, with `a` the heating rate of the air node
  at full power (C/h) and `T_cl` the arm's closed-loop time (`closed_loop_time_min` of the manager, from
  `heater_heating_time` and the cycle). The rule assumes a first-order room whose losses Kext cancels exactly; in a
  two-node room with emitter lag a window sees an effective capacity that depends on its duration, so this is an
  indicator only.

### Kint references (`vtbench reference <bench>`, `references.json`)

Measured per cell by short simulations of the cell's plant (`src/vtbench/reference.py`), written to
`<bench>/references.json` (part of the evaluation freeze: new values keep the runs, change the evaluation id) and read
by the metrics as `reference.<name>`:

- `kint_fixed_point` (reference 1, judges the learning): the Kint at which VT's Kint windows, as VT computes their
  ratio (`target_rate / rate`), leave the arm's Kint rule stationary on the simulated plant with that Kint held
  fixed: the median of the raw ratios equals 1 for the bounded-step rule (`KINT_MAX_STEP`: each window multiplies
  Kint by its bounded ratio), the geometric mean of the bounded ratios equals 1 for the weighted-mean rule
  (`KINT_ESTIMATE_MAX_RATIO`: Kint is the weighted geometric mean of the bounded window estimates). The rule is
  read from the arm's `auto_tpi_manager` (`kint_rule` of `vt_tpi.py`; an arm with neither constant stops the run).
- `kint_best_regulation` (reference 2, judges the target closed-loop time): over a sweep of Kint (factors 0.354 to 4
  of reference 1), among the Kint whose `comfort_grid_b.overshoot` is at most 0.15 C, the minimal
  `comfort_grid_b.lateness_min` is found (ties broken by `settled_regulation.rms`); reference 2 is the start of the
  lateness plateau: the smallest of those Kint whose lateness is at most 1.10 times the minimal lateness. A higher
  Kint gains little lateness beyond it for a stronger command. The grid is extended by a factor sqrt(2), up to twice,
  upwards when the minimal lateness is at the top of the grid, downwards when the plateau start is at the bottom.
  `references.json` keeps the whole curve (lateness, overshoot, RMS, steady error, median window ratio per Kint).
- `kint_min_lateness`: the Kint of the minimal lateness (the reference 2 of method version 1), reported.
- `kint_analytic` (`1 / (a x T_cl)`) and `kint_analytic_window` (the same with the effective rate of the plant over
  the median window duration: air rise after a full-power step held that long, emitter delay and lags and heat to the
  mass included, divided by the duration; exact linear solution of the plant), reported only.
- `kext_plant`: `b / a`, the Kext of every reference run.

Every reference run is the cell with the reference arm's tree (`--arm`), auto-TPI off (`auto_tpi_mode: false`, the
cell's events dropped), `tpi_coef_int` = the Kint under test, `tpi_coef_ext` = `kext_plant`, the cell's setpoint
program and outdoor value, 120 h (four morning rises of a day program starting at 06:00), the bench's seeds (one run
per seed, windows pooled). Its cell name is `kint_reference` (noise stream from the seed only), so cells with the same
physics and options share one study (the study key hashes the run inputs, the seeds, the search settings, a method
version, the snapshots, the simulation code and the environment). Each run is a process of its own and is cached by
its run key in `<cache>/references/runs/<run key>/`; a run whose process dies is recorded with its exit code and
stops the command after the batch; the command resumes from the cached runs.

How reference 1 holds Kint while measuring windows (option `kint_window_observer: true` of the adapter):

- Real VT code: the window logic is the arm's own `AutoTpiManager` (`_process_kint_window`, `_kint_window_duration`,
  the saturated-rise tracking, `update`, `on_cycle_started`, `on_cycle_completed`, `start_learning`). The adapter builds
  a second manager of the arm (the observer) with the thermostat's configuration, starts its learning session at the
  start of the run (`start_learning(reset_data=True)`), and feeds it exactly the calls the thermostat's own manager
  receives: the arguments of each `update` (the thermostat manager's `update` is wrapped: it runs unchanged, then the
  same arguments go to the observer) and the cycle start and end callbacks of the scheduler, registered after the
  handler's. Its configuration writes and notifications are off through VT's own switches
  (`_enable_update_config`, `_enable_notification`); no coefficient-written callback is set, so its learned values
  never reach the regulation.
- Why the windows are VT's: the window logic reads the room temperature, the setpoint, the cycle power and the clock,
  never Kint, so the observer opens and closes the windows VT's learning would on the same room trajectory; the
  regulation keeps the configured Kint (checked: the applied Kint is constant; the thermostat's own manager never
  learns). The observer's own Kint moves (it learns), which changes nothing but its counters; a session that would end
  (15 windows and 50 Kext samples) would stop the windows, which 120 h runs do not reach (recorded as
  `observer_session_ended`).
- The bench's own part: at each cycle end (after the observer's callback) it reads the observer's window state
  (`_kint_window_start`: start time, room temperature, planned duration; the Kint window counter; the room temperature
  and setpoint it holds) and, when a window was used for learning, records start and end values and recomputes the
  ratio with the arm's formula (mean gap / T_cl over the measured rate; the arm's bound for the bounded ratio) and the
  Kint factor its rule applies (`step_expected`: the bounded ratio, or for the weighted-mean rule the bounded ratio to
  the power 1 / (weight + 1) with weight = windows already learned + `KINT_START_WEIGHT`, capped at
  `KINT_MAX_WEIGHT`): `record.probes.kint_windows` (`kint_window_fields`). Check: the observer's Kint step over each
  window equals `step_expected` (`product_step_check` in `references.json`, 0 within rounding). Windows the arm does not
  learn from (crossed setpoint, closed by a saturated or invalid cycle) are not in the statistic (the crossed ones
  are counted).
- The search: the statistic of the arm's rule over the pooled windows per Kint (`fixed_point_ratio`; for the median, a
  window whose room did not rise counts as an infinite ratio;
  a Kint without any learned window counts as too high: the power stays saturated until the room is too close for a
  window); from the analytic value, steps of a factor 2 until the statistic changes side of 1, bisection on log Kint, then
  one run at the log-linear interpolation of the last bracket: 8 Kint values at most. `references.json` keeps every
  evaluated Kint with the spread of its ratios (min, quartiles, max, count) and the windows (seed, start, duration,
  temperatures, ratio).

Metric: `coefficient_tracking` (`docs/evaluation.md`): settle time within +-20 %, min and max ratio, final ratio,
time-averaged |ratio - 1|. For `calc.kint` its default reference is `reference.kint_fixed_point`, and it reports the
final ratio and the mean |ratio - 1| against `kint_best_regulation` and the analytic value too; without
`references.json` the metric fails (missing channel). Regulation: `settled_regulation` with `deadband: <number>`,
`stage_end: null`, `integral_terms: false`, and `comfort_grid_b` with `cut_state: null` (TPI has no deadband,
learning stage, integral or guard cut).

## Identity check of an option's neutral value

Two arms of different trees that must run alike (for example an option at its neutral value against the commit
without the option) are compared with `vtbench diff-runs <run> <run> --ignore run --ignore arm --ignore spec.arm
--ignore spec.algorithm_options`: every trace array and every other record value must be equal bit for bit.
