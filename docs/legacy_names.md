# Old bench names

For reading the results of the old bench chain only. The tool never uses these codes; a cell may carry an old
random-stream key in its `legacy` block, so that its sensor noise is the noise of the old runs (with the bench replica
of the old chain, since removed, the runs were reproduced bit for bit; with the product handler only the noise is
shared).

| Old code | Meaning | Tool name |
|---|---|---|
| `V` (plant) | two-node slow room, 1500 W, Ca 2.43e6 J/C, Cm 2.6e7 J/C, kam 120, kao 7.1, kmo 13.3 W/C, emitter delay 70 s + lag 520 s | plant `two_node_slow_heavy_walls`, emitter `delay_70s_lag_520s` |
| `pu` (sensor) | 0.01 C, sampled every 10 s, uniform noise +-0.02 C, reported on each 0.01 C change at most every 30 s, heartbeat 10 min | sensor `precise_0p01_noise_0p02_heartbeat_10min` |
| `M3` (plant) | two-node mass room, 1500 W, Ca 2e6 J/C, Cm 2e7 J/C, kam 150, kao 12, kmo 10 W/C | plant `two_node_mass_tau_3h_286h` |
| `M3F` (plant) | `M3` with emitter delay 170 s + lag 340 s | plant `two_node_mass_tau_3h_286h`, emitter `delay_170s_lag_340s` |
| `M3R` (plant) | `M3` with emitter delay 300 s + lag 1500 s | plant `two_node_mass_tau_3h_286h`, emitter `delay_300s_lag_1500s` |
| `M3F_a08`, `M3F_a12`, `M3F_b08`, `M3F_b12` | `M3F` with the heater power or the outdoor losses x 0.8 / x 1.2 from the start | not ported (a plant change at 0 h would apply the factors; a catalog entry if needed) |
| `S1` (plant) | one-node light room, 1500 W, C 5.84e5 J/C, k 30.9 W/C, emitter delay 132 s + lag 132 s | plant `one_node_light_tau_315min`, emitter `delay_132s_lag_132s` |
| `pq` (sensor) | 0.01 C, sampled every 10 s, no noise, reported on each change at most every 30 s, heartbeat 5 min | sensor `precise_0p01_no_noise_heartbeat_5min` |
| `f` (sensor, chain of `bench_tar_occ9`) | 0.1 C, sampled every 10 s, uniform noise +-0.05 C, published on each change of the 0.1 C value, heartbeat 30 min | sensor `coarse_0p1_noise_0p05_heartbeat_30min` |
| `f2` (sensor, older chains) | the same with noise +-0.02 C | not ported |
| `c01` (sensor) | named in a plan only (a 0.1 C sensor); never defined in the old chain | the 0.1 C sensor of the bench plans: `coarse_0p1_noise_0p05_heartbeat_30min` (port of `f`) |
| `sw` (actuator) | one switch driven by the VT cycle scheduler | actuator `switch_cycle_10min` (cycle 10 min) |
| `sw` with run key `_c4` | the same switch with a 4 min cycle | actuator `switch_cycle_4min` |
| `v00` (actuator) | one linear valve, whole-percent opening, VT valve defaults, SmartPI valve linearization off | actuator `valve_whole_percent_cycle_10min` |
| `D9` (outdoor) | 12 C until 102 h, then -5 C | `outdoor: {steps: [{from_h: 0, c: 12.0}, {from_h: 102, c: -5.0}]}` |
| `N3` (setpoint) | 20 C from 06:00, 19 C from 18:00 (run start 06:00) | `setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "18:00", c: 19.0}]}` |
| drift hook `{t_h, ua}` (tag `drift`) | at the first plant advance starting at or after `t_h`, kao and kmo x `ua`, state kept | `events: [{at_h: t_h, plant: {loss_factor: ua}}]` |
| `NONE` (supply cut) | no supply cut | no event |
| `DC10`, `DC2` | constant outdoor 10 C, 2 C | `outdoor: {constant_c: ...}` |
| `N4` | 20 C from 06:00, 18 C from 22:00 (run start 06:00) | `setpoint: {daily: [...]}`, `clock.start_local` |
| `S2` | old scenario id; its metric window start (24 h) was a queue event | `legacy.queue_marks_h: [24]` |
| `HEAT` | heating mode | cell `mode` |
| `init: cold`, `learning_start: bootstrap` | blank SmartPI, bootstrap learning start | `start: {learning_start: bootstrap}` |
| `CUR`, `CR25` (bslow arms) | SmartPI 0f91763; same with the b-episode cut at 25 % | arms `current`, `b_episode_cut_25pct` |
| noise key `<plant>\|S2\|HEAT\|<sensor>\|<seed>` (e.g. `V\|S2\|HEAT\|pu\|<seed>`, `M3F\|S2\|HEAT\|pu\|<seed>`) | sha256 seed of the sensor noise stream | `legacy.noise_stream_key: "V\|S2\|HEAT\|pu\|{seed}"` |

Old per-calculation log (`glog`) fields and their channel names: `pub` published, `sp` setpoint, `on_pct`
on_percent, `i_mode` integral_mode, `in_db` in_deadband, `in_core` in_core_band, `i_hold` integral_hold_source,
`p_mode` deadband_p_mode, `b_hist_n` b_history_len, `b_seen` b_windows_seen, `b_dropped` b_windows_dropped, `b_ok`
b_ok_count (the others keep their names). Old summary paths and their record paths: `vtbench/trace_diff.py`.
