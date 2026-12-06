# SmartPI adapter: how the bench drives SmartPI

Module: `src/vtbench/algorithms/smartpi.py` (every private SmartPI name lives there). Checked against SmartPI
`0f91763`, `4ef2c53` (1.0.0) and `cd8df41`.

The description chooses how an arm is driven with the top-level field `handler`:

| `handler` | What runs |
|---|---|
| `product` (default) | the arm's own handler (`handler.py`), created by the plugin factory (`factory.py`), driven through the `vtherm_api` contract by a simulated VT thermostat runtime |
| `legacy_bench_replica` | SmartPI built by the bench and driven by a replica of the handler, as the old bench chain did; used only to reproduce old results bit for bit (acceptance bench `slow_room_b_episode_cut`) |

`algorithm_options` (both modes): `name` (thermostat name, default `vtbench`), `home_position` (latitude, longitude;
default none). Product mode only: `config`, plugin options (keys of the plugin's `DEFAULT_OPTIONS`) that replace the
product defaults; the learning start comes from the cell (`start.learning_start`). Legacy mode only: `room_model`.

## Product mode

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
  `should_publish_intermediate`), `async_underlying_entity_turn_off` (cycle cancelled, switch off). Window, safety and
  power managers are inert; the HVAC off reason is none; attributes and state publication are not simulated.
  VT's own configuration entry: SmartPI proportional function, the actuator's cycle, minimal delays 0.
- Cycle scheduler: the replica of VT `cycle_scheduler.py` (switch, receipts), exposed through the scheduler contract.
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

## Legacy bench replica mode

### Construction

`SmartPI(hass=None, cycle_min, minimal_activation_delay=0, minimal_deactivation_delay=0, name, max_on_percent=None,
deadband_c, hysteresis_on, hysteresis_off, enable_valve_linearization=False, valve_curve_params, learning_start)`, the
values of the plugin's configuration defaults, then `configure_valve_linearization(False, params, valve_mode=False)`.

Differences with the product handler:
- `room_model`: the product passes `True`; option `room_model`, default `False` as the old benches.
- not called: `learning_block.configure`, `water.configure`, `restart_exclusion_probe` (no Home Assistant).
- Home position (option `home_position`): set on the model reader after construction; the product reads it from the
  Home Assistant configuration in the constructor (same method). No time zone.
- Queued fits: the event readers' fits run at once after every `calculate`, VT's positional recalculation included
  (`run_queued_sync`), and also while the learning is blocked; the product runs them from the handler's control only,
  not while the learning is blocked.

### Handler replica

`control_heating` follows the handler as the old benches copied it: guard cut (without `in_near_band`, as the product),
guard kick, `calculate` with `cycle_boundary` and the measurement id, then `start_cycle` with the force rule
(external force, calibration, or an on/off command whose on percent changed). Not reproduced from the handler:
`resolve_restart` before `calculate`, `note_control_exclusion`, room observations, `_process_learning` (see above),
the PWM cycle force option (refused when enabled), the persistence. The on/off test reads the algorithm's
`command_is_on_off` property; the product uses `learning_start.command_is_on_off(algo)`.

## Probes (read only, both modes)

- per calculation: `t, air, published, setpoint, kp, ki, integral, u_ff, on_percent, integral_mode, a, b, u_cmd, u_p,
  in_deadband, in_core_band, hvac_off, integral_hold_source, deadband_p_mode, b_history_len, b_windows_seen,
  b_windows_dropped, b_held, b_ok_count` (categorical values coded by first appearance). Product mode: a read-only
  wrapper of the instance's `calculate` records the row; the replica records it itself;
- `est.learn` wrapper: b windows added or dropped (time, time since the cut, sample, power window, added, cut);
- estimator state at build and at the end; hourly learning row (a, b, dead times, phase) after controls;
- product mode: `algorithm.runtime` in the record (task, executor job and store write counts, bus events, task
  errors, store keys, time zone).
