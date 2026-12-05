# SmartPI adapter: what the bench does around SmartPI

Module: `src/vtbench/algorithms/smartpi.py`. Checked against SmartPI 0f91763 (the arms of the acceptance bench).

## Construction

`SmartPI(hass=None, cycle_min, minimal_activation_delay=0, minimal_deactivation_delay=0, name, max_on_percent=None,
deadband_c, hysteresis_on, hysteresis_off, enable_valve_linearization=False, valve_curve_params, learning_start)`, the
values of the plugin's configuration defaults, then `configure_valve_linearization(False, params, valve_mode=False)`.

Differences with the product handler (`handler.py`):
- `room_model`: the product passes `True`; option `room_model`, default `False` as the old benches. The room history
  and room model observe the regulation and serve the restart decision; they do not command.
- not called: `learning_block.configure`, `water.configure`, `restart_exclusion_probe` (no Home Assistant entities).

## Around each calculation

- Home position (option `home_position`): set on the model reader after construction; the product reads it from the
  Home Assistant configuration in the constructor (same method).
- Queued fits: the event readers' fits run at once after every `calculate` (`run_queued_sync`), the next calculation
  applies the result. The product runs them in the executor after the handler's `calculate` only, and not while the
  learning is blocked: a fit queued by VT's positional recalculation is applied one calculation earlier here.

## Handler replica

`control_heating` follows the handler as the old benches copied it: guard cut (without `in_near_band`, as the product),
guard kick, `calculate` with `cycle_boundary` and the measurement id, then `start_cycle` with the force rule
(external force, calibration, or an on/off command whose on percent changed). Not reproduced from the 0f91763 handler:
`resolve_restart` before `calculate` (the calculation resolves a pending restart itself), `note_control_exclusion`,
room observations, `_process_learning` (see above), the PWM cycle force option (refused when enabled). The on/off test
reads the algorithm's `command_is_on_off` property; the product uses `learning_start.command_is_on_off(algo)` (phase
HYSTERESIS and the property not False).

## Probes (read only)

- per calculation: `t, air, published, setpoint, kp, ki, integral, u_ff, on_percent, integral_mode, a, b, u_cmd, u_p,
  in_deadband, in_core_band, hvac_off, integral_hold_source, deadband_p_mode, b_history_len, b_windows_seen,
  b_windows_dropped, b_held, b_ok_count` (categorical values coded by first appearance);
- `est.learn` wrapper: b windows added or dropped (time, time since the cut, sample, power window, added, cut);
- estimator state at build and at the end; hourly learning row (a, b, dead times, phase) after controls.
