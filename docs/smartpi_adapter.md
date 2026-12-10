# SmartPI adapter: how the bench drives SmartPI

Module: `src/vtbench/algorithms/smartpi.py` (every private SmartPI name lives there). Checked against SmartPI
`0f91763`, `4ef2c53` (1.0.0) and `cd8df41`.

An arm is driven by its own handler (`handler.py`), created by the plugin factory (`factory.py`), through the
`vtherm_api` contract by a simulated VT thermostat runtime (description field `handler`: `product`, the default and
only mode). The bench replica of the old bench chain (SmartPI built by the bench, a copy of the handler) was removed
once its acceptance comparison was closed; its last lot is the frozen record of `slow_room_b_episode_cut` before it
moved to the product handler.

`algorithm_options`: `name` (thermostat name, default `vtbench`), `home_position` (latitude, longitude; default none),
`config`: plugin options (keys of the plugin's `DEFAULT_OPTIONS`) that replace the product defaults; the learning
start comes from the cell (`start.learning_start`: `bootstrap` or `direct`, the plugin's `smart_pi_learning_start`
option in the thermostat's plugin entry; the product applies it to a blank start, and every run starts blank).

`water`: the hot-water option of the SmartPI thermostat, `{curve, emitter, use_sensor, heating_unavailable}`, allowed
only on a cell with a `water` section (`simulation/water.py`). The adapter writes it into the thermostat's plugin
entry options, where the handler reads the per-thermostat keys (`smart_pi_water_curve`, `smart_pi_water_emitter`,
`smart_pi_water_use_sensor`, `smart_pi_water_sensor`, `smart_pi_heating_unavailable_entity`; none of them is in
`DEFAULT_OPTIONS`, so they cannot go through `config`): the sensor key is set to the simulated water sensor
(`sensor.vtbench_water`) when `use_sensor` is true, the heating-unavailable key to
`binary_sensor.vtbench_heating_unavailable` when `heating_unavailable` is true. SmartPI reads both entities from
`hass.states` at each calculation; the simulation sets them as string states (water temperature, `on` while the burner
is off). The published `water` block at the end of the run is in `record.algorithm.water`. An arm whose SmartPI has no
hot-water option stops the run (`the arm's SmartPI has no hot-water option`).

Timed services (cell `events`): `request_calibration`, the user's calibration request. Home Assistant's
`vtherm_smartpi.force_smartpi_calibration` service resolves the thermostat entity, which has no method of that name,
and awaits its algorithm handler's `service_force_smartpi_calibration()`; the adapter awaits that same method at the
event's time (the request, the bus event, the handler's forced control, attribute update, state write and save). The
answer of the request (published `calibration.last_request`, e.g. `started`, `refused: learning stage`, `started:
measurement pulse` in the direct start's learning stage) is recorded with the call (`record.probes.service_calls`:
`[t, service, data, answer]`).

## How the arm runs

### Real product code

Everything of the arm: the factory, the handler (configuration merge, construction of SmartPI with `room_model=True`,
stores, learning block and hot-water configuration, restart decision, control exclusion, room history and room model
observations, learning jobs, calibration report, guards, cycle start and force rule, recalculation timer, cycle
reset on resume), SmartPI itself; the `vtherm_api` package of the dependency snapshot (receipts, contract).

Order of the calls (VT `ThermostatProp.async_startup` for a plugin registered after the thermostat entity):
`factory.create(runtime)`, `init_algorithm()`, `on_scheduler_ready(scheduler)`, `async_added_to_hass()`; VT's startup
(indoor and outdoor values, `update_states`: positional recalculation, `async_control_heating(force=True)`,
`on_state_changed(True)`; a recalculation); `async_startup()`. In the run: indoor report or outdoor change ->
positional `prop_algorithm.calculate(...)` then `async_control_heating(force=False)`; VT periodic timer (every
cycle) -> `async_control_heating(timestamp)`; setpoint change -> `update_states`.

### Simulated (`simulation/vt_replica/`, `simulation/ha_standins.py`)

- VT thermostat runtime (`runtime.py`, `InterfaceThermostatRuntime` + temperature timestamps): measurements, EMA and
  slope (replica of VT's helpers), setpoint, HVAC mode, `on_percent` (clamp by `max_on_percent`, none), device state,
  `async_control_heating` (slope ageing of VT's window manager, the handler's `control_heating`, then
  `should_publish_intermediate`), `async_underlying_entity_turn_off` (cycle cancelled, switch off or valve closed). Window, safety and
  power managers are inert; the HVAC off reason is none; attributes and state publication are not simulated (the
  entity's `_attr_extra_state_attributes` holds a `specific_states` mapping the plugin writes into; nothing reads it).
  VT's own configuration entry: SmartPI proportional function, the actuator's cycle, minimal delays 0.
  Over a valve (`valve` actuator): `valve_open_percent`, `_auto_regulation_dpercent`, `_auto_regulation_period_min`
  and one underlying valve whose opening settings (`_min_opening_degree`, `_max_opening_degree`,
  `_max_closing_degree`, `_opening_threshold`, `_has_valve_control`) are VT's defaults or the ones of the actuator (the
  private attributes SmartPI's valve settings check reads: a remap sets its `opening_remap` repair when linearization
  is on, through the repair-issue stand-ins); the recalculation is `ThermostatOverValve.recalculate` (five positional
  arguments, period gate, the command retained as a whole percent); `valve_diagnostics` is not simulated (an error if
  read). SmartPI's valve linearization stays at its configured default (off) unless the bench `config` sets
  `smart_pi_enable_valve_linearization: true`; the curve is then SmartPI's two-slope curve with
  `smart_pi_min_valve`, `smart_pi_knee_valve`, `smart_pi_max_valve` (defaults 7, 15, 100; its knee is at 90 % of the
  demand), all keys of the plugin's `DEFAULT_OPTIONS`, so they go through `config` like any other option. The
  linearization applies only to a valve actuator.
- Cycle scheduler: the replica of VT `cycle_scheduler.py` (switch and valve paths, receipts), exposed through the
  scheduler contract (`is_valve_mode` true for a valve).
- Home Assistant: `hass.config` (home position, time zone, language `en`), the plugin's config entry for the
  thermostat (options: the bench's `config`, the cell's learning start and the hot-water option), `states.get` (the
  two entities of a hot-water cell, none otherwise); the bus,
  VT events, persistent notifications and repair issues are recorded; translations are empty; the entity registry is
  empty (no entity platform is set up: the plugin's diagnostic sensor does not exist, `async_get_entity_id` answers
  None).
- Time zone: the fixed offset (`Etc/GMT±h`) in which the simulated wall clock reads `clock.start_local` at t = 0, so
  that the local time seen by SmartPI matches the setpoint programs (no daylight saving time).
- `time.time` / `time.monotonic` and `homeassistant.util.dt.now` / `utcnow` follow the simulated clock;
  `datetime.now()` does not (SmartPI uses it only for diagnostic dates).
- Store: in memory, with the JSON round trip of the file store and Home Assistant's debounce of delayed writes. A
  delayed write fires before any other event of the same instant and does not advance the plant. In a run
  without a restart event (none exists yet) nothing reads a store back: a write keeps its timing and is counted, but
  the data function is not called and there is no JSON round trip (a load after such a write fails loudly). Checked
  on a 24 h run of `cd8df41`: traces and record bitwise equal to the run with materialised writes
  (`vtbench run --materialise-store-writes`), 7.3 s against 9.6 s.

### Timing of tasks and executor jobs

There is no event loop and no executor. A task (`async_create_task`, `async_create_background_task`) runs to its end
once the simulated event that created it has been handled, at the same simulated time; until then `done()` is false,
as in Home Assistant (two controls of the same event start one learning task). An executor job runs at once inside its
task: its computing time is not simulated, its result is in place before the next simulated event. For the event
readings this is the product's own rule (the next calculation applies the fit); the room model applies its result in
the task. A timer action that is a coroutine starts at once (Home Assistant starts it eagerly).

## Probes (read only)

Values come from SmartPI's published diagnostics wherever SmartPI publishes them: the live tree of its diagnostic
sensor (`SmartPI.get_published_diagnostics()`), a public contract read by dashboards and pinned by SmartPI's tests.
The adapter builds only the blocks it reads (`control`, `power`, `temperature`, `model`, `learning`, `feedforward`,
`calibration`) with SmartPI's own block builders, after each calculation: the whole tree costs 12 % of a run, the
first six blocks 6 % (over the 5 % aimed at, kept: they are the values the metrics read; measured on a 24 h product
run of `0f91763`); building them changes nothing in the run (checked: identical run with and without; with the
calibration block, a 48 h run of `0f91763` keeps its plant, cycles and earlier channels bit for bit). A published key the arm lacks stops the run (`arm X: SmartPI's published
diagnostics have no 'block.key'`). The tree rounds values: `a`, `b`, `kp`, `ki` and the integral to 6 decimals,
the power chain to 0.1 % (`on_percent`, `u_ff`, `u_cmd`, `u_p` are the published percents / 100).

- per calculation (`calc.*`): `t, air, published, setpoint, hvac_off` (simulation); `kp, ki` (`control`),
  `integral, integral_mode, integral_hold_source` (`temperature`), `u_ff, on_percent, u_cmd, u_p` (`power`:
  `ff_percent`, `next_cycle_percent`, `command_percent`, `p_percent`), `a, b` (`model`), `in_deadband` (`control`),
  `deadband_p_mode` (`feedforward`), `b_history_len, b_ok_count` (`learning.emea_samples_b`,
  `learning.accepted_updates_b`); internal: `in_core_band` (|published - setpoint| < the deadband), `b_windows_seen,
  b_windows_dropped, b_held` (b-episode variants; -1 or 0 when the arm has none); learning start, pulses,
  calibration and response model, published: `phase` (`control.phase`: `Hysteresis` and `Learning` are the learning
  stage of the bootstrap and of the direct start), `start_pulse_step` (`learning.start.pulse`: none, rest, full power,
  stop), `pulses_done` (`learning.start.pulses_done`), `values_kept` (`learning.start.values_kept`),
  `calibration_state` (`calibration.state`: idle, waiting, or the step of its pulse), `calibration_pulses`
  (`calibration.pulses_done`), `a_history_len` (`learning.emea_samples_a`), `dead_time_s`,
  `response_time_constant_s` (`model.*` of the response model; NaN while none is published), `emitter_lag_s` (their
  sum: SmartPI's emitter lag), `response_model_published`. Categorical values are coded by first appearance. A
  read-only wrapper of the instance's `calculate` records the row;
- hourly learning row after controls: `a, b, phase` published, the dead time of the active mode published, of the
  other mode internal;
- `record.algorithm`: `final` (a, b, integral, kp, ki), `learn_ok_count_a/b`, dead times, `first_stable_h` (first
  hourly row whose published phase is stable) from the published tree; `a_history_rel`, `response_lag_s`,
  `deadband_c` internal; from the calculation rows: `learning_stage_end_h` (first calculation whose published phase
  is out of the learning stage), `values_kept_h`, `response_model_h`; at the end, published: `start`
  (`learning.start` without its local date text), `response_model`, `calibration_end` (the calibration block without
  its date texts and interruptions);
- `record.probes.pulses` (columns `pulse_fields`: start, end, heating step start and end, calibration, requested,
  heated, ended; simulation seconds, NaN for a step not reached) and `pulse_end_reasons`: internal (`_start.pulse.
  history` and `.current`, monotonic times converted): SmartPI publishes only the step of the pulse in progress and the
  count, and the published steps per calculation (`start_pulse_step`, `calibration_state`) agree with these rows;
- `record.probes.calibration_changes` (`[t, state, result, pulses_done]` at each change of the published block),
  `calibrations` (one entry per calibration: from the calculation where the published state leaves `idle` to the one
  where it is `idle` again, with the published result, pulses, readings, values in force, what it corrected, and the
  published emitter lag at its start and end) and `calibration` (the first request: `requested_s`, `request_answer`,
  `started_s`, `finished_s`, `outcome`, `pulses`, `applied`: `a`/`b` from the published `corrected` words, and
  `emitter_lag` when the published emitter lag differs at the start and the end of the calibration: SmartPI publishes
  no flag of its response model's calibration rule; None without a request);
- `record.probes.b_windows`: the b windows added or dropped by the estimator's `learn` (time, time since the passive
  cut, sample, power window, added, cut), internal: SmartPI publishes no window event;
- `record.probes.estimator_state` at build and at the end: the b history size (published) and the state of a
  b-episode variant (internal, absent from other arms);
- `algorithm.runtime` (task, executor job and store write counts, bus events, task errors, store keys,
  time zone).

Internal probes (values SmartPI does not publish) are declared in one place, `INTERNAL_PROBES` of `smartpi.py`, by
attribute path. A required one that the arm lacks stops the run when the handler is built (`arm X: SmartPI has no
'path' (internal probe 'name')`); the attributes of b-episode variants are optional (absent from unpatched arms).
