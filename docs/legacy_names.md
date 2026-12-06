# Old bench names

For reading the results of the old bench chain only. The tool never uses these codes; a cell may carry an old
random-stream key in its `legacy` block, so that its sensor noise is the noise of the old runs (with the bench replica
of the old chain, since removed, the runs were reproduced bit for bit; with the product handler only the noise is
shared).

| Old code | Meaning | Tool name |
|---|---|---|
| `V` (plant) | two-node slow room, 1500 W, Ca 2.43e6 J/C, Cm 2.6e7 J/C, kam 120, kao 7.1, kmo 13.3 W/C, emitter delay 70 s + lag 520 s | plant `two_node_slow_heavy_walls`, emitter `delay_70s_lag_520s` |
| `pu` (sensor) | 0.01 C, sampled every 10 s, uniform noise +-0.02 C, reported on each 0.01 C change at most every 30 s, heartbeat 10 min | sensor `precise_0p01_noise_0p02_heartbeat_10min` |
| `sw` (actuator) | one switch driven by the VT cycle scheduler | actuator `switch_cycle_10min` (cycle 10 min) |
| `DC10`, `DC2` | constant outdoor 10 C, 2 C | `outdoor: {constant_c: ...}` |
| `N4` | 20 C from 06:00, 18 C from 22:00 (run start 06:00) | `setpoint: {daily: [...]}`, `clock.start_local` |
| `S2` | old scenario id; its metric window start (24 h) was a queue event | `legacy.queue_marks_h: [24]` |
| `HEAT` | heating mode | cell `mode` |
| `init: cold`, `learning_start: bootstrap` | blank SmartPI, bootstrap learning start | `start: {learning_start: bootstrap}` |
| `CUR`, `CR25` (bslow arms) | SmartPI 0f91763; same with the b-episode cut at 25 % | arms `current`, `b_episode_cut_25pct` |
| noise key `V\|S2\|HEAT\|pu\|<seed>` | sha256 seed of the sensor noise stream | `legacy.noise_stream_key: "V\|S2\|HEAT\|pu\|{seed}"` |

Old per-calculation log (`glog`) fields and their channel names: `pub` published, `sp` setpoint, `on_pct`
on_percent, `i_mode` integral_mode, `in_db` in_deadband, `in_core` in_core_band, `i_hold` integral_hold_source,
`p_mode` deadband_p_mode, `b_hist_n` b_history_len, `b_seen` b_windows_seen, `b_dropped` b_windows_dropped, `b_ok`
b_ok_count (the others keep their names). Old summary paths and their record paths: `vtbench/trace_diff.py`.
