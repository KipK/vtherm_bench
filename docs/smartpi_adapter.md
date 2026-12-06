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
start comes from the cell (`start.learning_start`).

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
  power managers are inert; the HVAC off reason is none; attributes and state publication are not simulated.
  VT's own configuration entry: SmartPI proportional function, the actuator's cycle, minimal delays 0.
  Over a valve (`valve` actuator): `valve_open_percent`, `_auto_regulation_dpercent`, `_auto_regulation_period_min`
  and one underlying valve with the default opening settings (what SmartPI's valve settings check reads); the
  recalculation is `ThermostatOverValve.recalculate` (five positional arguments, period gate, the command retained as
  a whole percent); `valve_diagnostics` is not simulated (an error if read). SmartPI's valve linearization stays at
  its configured default (off).
- Cycle scheduler: the replica of VT `cycle_scheduler.py` (switch and valve paths, receipts), exposed through the
  scheduler contract (`is_valve_mode` true for a valve).
- Home Assistant: `hass.config` (home position, time zone, language `en`), the plugin's config entry for the
  thermostat (options: the bench's `config` and the cell's learning start), `states.get` (none set so far); the bus,
  VT events, persistent notifications and repair issues are recorded; translations are empty.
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
The adapter builds only the blocks it reads (`control`, `power`, `temperature`, `model`, `learning`, `feedforward`)
with SmartPI's own block builders, after each calculation: the whole tree costs 12 % of a run, these blocks
6 % (over the 5 % aimed at, kept: they are the values the metrics read; measured on a 24 h product run of `0f91763`); building them changes nothing in the run (checked:
identical run with and without). A published key the arm lacks stops the run (`arm X: SmartPI's published
diagnostics have no 'block.key'`). The tree rounds values: `a`, `b`, `kp`, `ki` and the integral to 6 decimals,
the power chain to 0.1 % (`on_percent`, `u_ff`, `u_cmd`, `u_p` are the published percents / 100).

- per calculation (`calc.*`): `t, air, published, setpoint, hvac_off` (simulation); `kp, ki` (`control`),
  `integral, integral_mode, integral_hold_source` (`temperature`), `u_ff, on_percent, u_cmd, u_p` (`power`:
  `ff_percent`, `next_cycle_percent`, `command_percent`, `p_percent`), `a, b` (`model`), `in_deadband` (`control`),
  `deadband_p_mode` (`feedforward`), `b_history_len, b_ok_count` (`learning.emea_samples_b`,
  `learning.accepted_updates_b`); internal: `in_core_band` (|published - setpoint| < the deadband), `b_windows_seen,
  b_windows_dropped, b_held` (b-episode variants; -1 or 0 when the arm has none). Categorical values are coded by
  first appearance. A read-only wrapper of the instance's `calculate` records the row;
- hourly learning row after controls: `a, b, phase` published, the dead time of the active mode published, of the
  other mode internal;
- `record.algorithm`: `final` (a, b, integral, kp, ki), `learn_ok_count_a/b`, dead times, `first_stable_h` (first
  hourly row whose published phase is stable) from the published tree; `a_history_rel`, `response_lag_s`,
  `deadband_c` internal;
- `record.probes.b_windows`: the b windows added or dropped by the estimator's `learn` (time, time since the passive
  cut, sample, power window, added, cut), internal: SmartPI publishes no window event;
- `record.probes.estimator_state` at build and at the end: the b history size (published) and the state of a
  b-episode variant (internal, absent from other arms);
- `algorithm.runtime` (task, executor job and store write counts, bus events, task errors, store keys,
  time zone).

Internal probes (values SmartPI does not publish) are declared in one place, `INTERNAL_PROBES` of `smartpi.py`, by
attribute path. A required one that the arm lacks stops the run when the handler is built (`arm X: SmartPI has no
'path' (internal probe 'name')`); the attributes of b-episode variants are optional (absent from unpatched arms).
