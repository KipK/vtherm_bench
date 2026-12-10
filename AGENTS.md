# AGENTS.md - using vtbench

`vtbench` is a closed-loop bench for Versatile Thermostat algorithms. A bench is a folder with a `bench.yaml`: arms
(source trees at git refs, optionally patched), cells (plant + emitter + sensor + actuator + outdoor + setpoint
program), seeds, metrics and pass/fail rules. The tool snapshots the arms, simulates every arm x cell x seed in a
process pool, then evaluates the rules into a verdict per variant arm (ADOPT, REJECTED, NO GAIN, ...).
This file is a usage guide; for design see `README.md`, `docs/evaluation.md`, `docs/smartpi_adapter.md`,
`docs/vt_tpi_adapter.md`.

## Setup

- Venv: `<venv>` below, a Python 3.14 venv set up from `environment/requirements-frozen.txt` (exact package set,
  installed with `--no-deps`; the tool is `pip install -e .`, see README "Install"). Run `<venv>/bin/vtbench <command> ...`
  or `<venv>/bin/python -m vtbench.cli ...`. Do not install or upgrade packages: the environment is part of the
  freeze.
- Machine config `~/.config/vtbench/config.yaml` (or the path in `VTBENCH_CONFIG`, or the global flag
  `vtbench --config FILE <command>`, placed BEFORE the command):
  ```yaml
  repositories:            # name -> local git clone
    vtherm_smartpi: /path/to/repo
    vtherm_api: /path/to/repo
    versatile_thermostat: /path/to/repo       # arms of the vt_tpi adapter
  cache_dir: ~/.cache/vtbench
  ```
  Only these two keys exist. Every `source` and `dependencies` name of a bench must be a key of `repositories`.
- Cache `<cache_dir>/`: `arms/<source>-<commit10>-<key12>/` (read-only snapshots of arms and dependencies, shared by
  all benches, built once; tracked symbolic links pointing outside the tree are left out and listed in the manifest);
  `runs/<bench>/store/<run key>/` (the runs of the bench, keyed by their own inputs, section "Run reuse");
  `runs/<bench>/<freeze id>/` (the lot: links to the stored runs, progress, logs), `runs/<bench>/pilot/`,
  `runs/<bench>/unfrozen/` (single `run`s). `VTBENCH_CATALOG` overrides the catalog folder.
- `<bench>` argument of every command: the bench folder or its `bench.yaml`. Paths inside `bench.yaml` are relative to
  the bench folder and may not leave it.
- Exit codes: 0 ok; 1 freeze mismatch, failed runs or isolation failure; 2 `error: ...` (bad description, config,
  snapshot, catalog name, missing channel).

## Workflow

1. Create `<somewhere>/<bench_name>/bench.yaml` (section "bench.yaml"); put patches in `arms/` of the folder.
2. `vtbench validate <bench>`: schema, presence of `duration_h`/`cells`/`seeds`, catalog names, options of every
   arm x cell, timed events, metrics, rules (fast, no machine config needed). It does NOT check git refs (`snapshot`)
   nor the product's own option keys (checked when a run builds the handler: run the pilot).
3. `vtbench snapshot <bench>`: builds the arm trees (git archive of the ref, patch, untracked tarball) and checks that
   the arm package and `vtherm_api` import from the snapshots only. Cached: reruns are instant.
4. `vtbench pilot <bench>`: the `pilot` section (a few cheap runs, always rerun, never evaluated). Look at the
   report `<bench>/report_pilot/index.html` (charts of every run, provisional rule table) and the log before
   committing to a lot. Skip if the bench is a copy of one already piloted.
5. vt_tpi benches that track Kint: `vtbench reference <bench>` (one background job, a few minutes): measures the Kint
   references of each cell by short simulations into `<bench>/references.json` (section "Reference values").
   Then `vtbench freeze <bench>`: writes `freeze.json` next to `bench.yaml`. The freeze id names the lot folder.
6. `vtbench lot <bench> [--jobs N]`: the whole lot. Heavy and long (see Rules). A 288 h SmartPI run takes up to
   about 10 min (arms that build the room model); a 240 h vt_tpi run about 10 s.
   It prints the path of the live report `<bench>/report/index.html`: give it to the owner, who follows the lot in a
   browser (the page reloads its data every 10 s while the lot runs; section "Report", viewing).
7. `vtbench eval <bench>`: `results/eval.json` and `results/eval.md` in the bench folder. Read `eval.md`. Then
   `vtbench report <bench>` so that the page shows the final verdict (it shows a provisional rule table until then).
8. `vtbench clean <bench>`: delete run data when done (keeps the current lot and the stored runs it uses; `--all`:
   everything).

Freeze and refreeze:
- `lot` and `eval` refuse to start when a fresh computation differs from `freeze.json` (it prints each difference),
  and `lot` checks again after it ends. Any byte of `bench.yaml` (comments, `question`, `pilot` included), of a
  patch, of `metrics.py`, of the catalog entries used, or of the `vtbench` source or the Python environment counts.
  Fix: `vtbench freeze <bench>` again (no confirmation).
- A change of run inputs (arms, refs, patches, dependencies, cells, seeds, `duration_h`, `clock`,
  `algorithm_options`, `handler`, catalog entries, simulation code, environment) gives a NEW freeze id: a new lot
  folder. Only the runs whose own inputs changed run again (section "Run reuse"): adding seeds, cells or arms runs
  the new runs only; a change of simulation code, environment or a dependency reruns everything. Simulation code = every module of `src/vtbench/` except the command line
  (`cli.py`), the orchestration (`runner/`: worker processes, scheduling, progress, memory watch), the report
  (`report/`), `freeze.py`, `trace_diff.py`, `reference.py` (none of them changes a run), the metric and evaluation
  code (evaluation part) and the adapters of other algorithms. A change of these modules only needs a refreeze (the
  hash of the whole tool source is recorded too), with the same ids.
- A change of evaluation only (`metrics`, `tables`, `rules`, `precondition`, `validity`, `reported_cells`,
  `evaluation`, `metrics.py`, `references.json`, metric/evaluation code) keeps the freeze id: refreeze, the runs stay valid, `eval`
  recomputes the metrics from the traces; logged in `evaluation_changes` of `freeze.json`. State such a change in the
  report. A change of `question` or `pilot` only needs the refreeze (same ids, nothing logged).
- `vtbench freeze <bench> --check` only compares (exit 1 on mismatch).
- `clean` without a `freeze.json` refuses (nothing is "current" to keep) unless `--all`.
- Resume: an interrupted `lot` is simply started again; runs already done in the run store are skipped (linked),
  failed runs are retried. `lot` also refuses when `duration_h` is missing.
- `eval --no-freeze-check` is a draft evaluation (the report says the freeze was not checked): never use it for a
  result you report as final.

## Run reuse

A run is stored under a key of its own inputs, not under the freeze id: `<cache>/runs/<bench>/store/<run key>/`.
The run key (`src/vtbench/runner/store.py`) hashes:
- the resolved run specification (the `spec` of `record.json`: arm and cell names, seed, duration, plant, emitter,
  sensor, actuator, outdoor and setpoint programs, learning start, noise streams, merged options, timed events and
  plant changes, handler, clock);
- the hashes of the cell's four catalog entries;
- the arm snapshot key (commit, patch, archive) and every dependency snapshot key of the bench;
- the algorithm, the simulation code digest of that algorithm (the freeze's `simulation_code`) and the Python
  environment record.

What reruns: a run whose key changed, i.e. its arm tree or options, its cell (catalog entry, programs, events,
options), its seed, `duration_h`, `clock`, `handler`, a dependency, the simulation code or the environment. A change
of simulation code or environment reruns every run. What is reused: every run whose key is unchanged, whichever lot
made it: adding seeds, cells or arms, or editing notes, the question, the reference arm, the pilot or the evaluation
sections runs only the new runs (the freeze id still changes when the run inputs of the description change, giving
a new lot folder that links the stored runs). A stored run is done when its `key.json` holds its key, its record
and trace exist without `error.json`, and the record's spec and arm snapshot are those of the key.

The lot folder `<cache>/runs/<bench>/<freeze id>/` holds `runs.json` (run id -> key) and one relative link per run
(`<arm>/<cell>/seed_<n>` -> `../../../store/<key>`): `eval`, `report` and `--runs DIR` read it as before. The pilot
and `run` keep their own folders (never stored, never reused).
Lots made before the store (run folders inside the lot folder): `vtbench migrate <bench>` moves the runs of the
current freeze's lot into the store unchanged; lots of other freezes cannot be keyed (their inputs are not
recorded completely) and stay as they are until `clean`. `lot` refuses a lot folder of the old layout until it is
migrated.

## Commands

All take `<bench>` first (except the two `diff-*`). Output goes to stdout; run data to the cache; results to the bench.

| Command | Flags | Effect and outputs |
|---|---|---|
| `validate` | | parse the description, lot inputs, catalog names, options, events, metrics and rules, the `validity.identical_until` channels (bare calculation channel names of the adapter: `t`, not `calc.t`); prints counts (arms, runs in the lot, metrics, rules) |
| `snapshot` | | build/find `<cache>/arms/*`; prints `built`/`cached` per arm and dependency, then isolation per arm |
| `freeze` | `--check` | write `<bench>/freeze.json` (`freeze_id`, `evaluation_id`, hashes), or compare only |
| `pilot` | `--jobs N` (3), `--min-free-mb M` (1500) | the `pilot` section into `<cache>/runs/<bench>/pilot/` (arms x seeds x cells, `duration_h` of the pilot or of the bench); no freeze needed; live report in `<bench>/report_pilot/` |
| `lot` | `--jobs N` (3), `--min-free-mb M` (1500) | every arm x seed x cell not yet in the run store into `<cache>/runs/<bench>/store/`, linked from `<cache>/runs/<bench>/<freeze id>/`, plus `progress.jsonl`, `lot.json`, `logs/`; live report in `<bench>/report/`. Stops (exit 1) when the machine's available memory falls under M MB (0: no limit): rerun with fewer `--jobs`, it resumes |
| `report` | `--pilot`, `--runs DIR`, `--out DIR`, `--serve`, `--port P` (8765) | rebuild the HTML report from the run data, no simulation: the lot of the recorded freeze (`<bench>/report/`), the pilot (`<bench>/report_pilot/`) or another runs folder (`DIR/report`). Shows the final verdict when `results/eval.json` belongs to the same freeze. `--serve`: no rebuild; serve that folder on `http://127.0.0.1:P/` in the foreground until Ctrl-C (exit 2 when it holds no page) |
| `eval` | `--runs DIR` (other runs folder), `--out DIR` (default `<bench>/results`), `--recompute` (all metrics again from the traces), `--no-freeze-check` | `eval.json`, `eval.md`; prints runs, failed, missing, validity, precondition, verdicts. Exit 0 whatever the verdict |
| `reference` | `--cell C` (repeatable, default all), `--arm A` (default the reference arm), `--seeds N ...` (default the bench's), `--jobs N` (2), `--min-free-mb M` (1500) | vt_tpi: the Kint references of each cell (short runs, cached in `<cache>/references/<study key>/`) into `<bench>/references.json`; prints the values per cell. Refreeze afterwards (evaluation part). Exit 1 when the search fails |
| `clean` | `--all` | remove the pilot, the lots of other freezes and the stored runs the current freeze does not use (when the freeze matches the bench; else the store is kept whole); `--all` the current lot and the store too. Without a `freeze.json` it refuses (exit 1) unless `--all` |
| `migrate` | | move the runs of the current freeze's lot from the old layout (run folders inside the lot folder) into the run store, byte for byte, and link them; refuses on a freeze mismatch or when a record's freeze id, run specification or arm snapshot differs (nothing moved). Lots of other freezes are listed and left as they are |
| `run` | `--arm A --cell C --seed N` (required), `--hours H`, `--out DIR`, `--materialise-store-writes` | ONE run in the current process (debug; needs no freeze) into `<cache>/runs/<bench>/unfrozen/<arm>/<cell>/seed_<N>/` or `--out`. A long run blocks: use `--hours` small |
| `diff-traces` | `old new [--until-h H]` | compare a run of the OLD bench chain (`runs/<key>.json` + `traces/<key>.npz`, harness block `db` or `hu`) with a run folder, bit for bit; `--until-h`: grid and calculations up to H only, no summary; old channels the tool does not record are listed, not compared |
| `diff-runs` | `first second`, `--ignore PATH` (repeatable dotted record path) | compare two run folders of this tool, bit for bit (identity checks after a code change, or of two arms that must run alike: `--ignore run --ignore arm --ignore spec.arm --ignore spec.algorithm_options`); prints IDENTICAL/DIFFERENT |

`lot`/`pilot` use persistent worker processes (one arm each); every simulation of the tool (workers, reference
runs, `vtbench run` in its own process) uses one BLAS/OpenMP thread (`src/vtbench/threads.py`). A failed run is recorded in
`error.json`, the lot goes on, the exit code is 1. A worker that dies during a run (killed, crashed) is noticed at
once (its output stream closes): the run is recorded as failed with `worker exited with code N`, a new worker takes
the remaining runs. Each finished run prints its worker's peak memory; the summary line
gives the largest worker peak, all workers together and the lowest available memory of the machine.

Sizing (8 GB machine, measured 2026-12-06 on the 16 runs of `slow_room_b_episode_cut`, 288 h, with the bench replica
handler since removed: about 75 s of CPU per run):
`--jobs 3` is the default and the right value. A worker's peak memory is about 300 MB after its first run; it then
stays flat (the worker frees each run's objects before the next; before that fix it grew by 50-100 MB per 288 h run);
a vt_tpi product worker stays near 220 MB on 240 h runs. With 4 workers each run took 149 s of CPU against 88-91 s with 3 workers in the same session (71-73 s on a
quiet machine): the cores are shared with the editor, so a fourth worker lowers the throughput (16 runs: about
600 s at 4 workers against 470 s at 3) and it pushed the available memory under 1.5 GB (the lot stopped by itself).

## bench.yaml

Strict: an unknown key anywhere is an error (`unknown keys [...]`). Names (bench, arm, dependency, cell, algorithm,
source, handler) are lower case letters, digits and underscores, starting with a letter. YAML anchors and `<<:` merges
work. Top level:

| Key | Req | Meaning |
|---|---|---|
| `name` | yes | bench name = cache folder name (use the folder name) |
| `question` | yes | the question the bench answers, one or two sentences |
| `algorithm` | yes | `smartpi` (SmartPI plugin) or `vt_tpi` (VT's built-in TPI and auto-TPI) |
| `source` | yes | repository name (machine config) holding the arm trees (`vtherm_smartpi`, `versatile_thermostat`) |
| `arms` | yes | mapping name -> arm (below), at least one |
| `reference_arm` | yes | the arm the others are judged against (one of `arms`) |
| `dependencies` | no | name -> `{ref, import_root: "."}`: repositories imported by the arms (`vtherm_api`, `import_root: src`) |
| `cells` | yes* | name -> cell (below) |
| `seeds` | yes* | list of integers (noise streams); the noise floor comes from the spread of the reference over seeds |
| `duration_h` | yes* | simulated hours per run (positive number); 288 is the usual length |
| `clock` | no | `{start_local: "HH:MM"}` wall clock at t = 0 (default `"06:00"`), quoted |
| `handler` | no | `product` (default and only mode): the arm's own plugin handler through the `vtherm_api` contract |
| `algorithm_options` | no | smartpi: `name` (default `vtbench`), `home_position: [lat, lon]` (a valid position on the simulated calendar; the plant has no sun); `config: {plugin option: value}` (keys of the plugin's `DEFAULT_OPTIONS`, unknown keys are errors; the learning start is NOT set here but in the cell). vt_tpi: `name`, `config: {VT configuration key: value}` (values of the `CONF_*` constants of the arm's `const.py`; `tpi_coef_int`, `tpi_coef_ext` required; cycle and minimal delays belong to the actuator), `kint_window_observer`
(default false; true: VT's Kint windows observed with Kint held, used by `vtbench reference`). smartpi: `water` (the hot-water option, section "Hot-water cells"). Arms and cells may add their own `options` (below) |
| `pilot` | no | `{cells: [...], seeds: [...], arms: [...] (default all), duration_h}` |
| evaluation keys | no | `metrics`, `tables`, `rules`, `precondition`, `validity`, `reported_cells`, `evaluation` (below) |

(*) required by `validate` (a lot needs all three); the schema alone accepts a description without them.

Arm: `{ref (required), patch, untracked, options, note}`. `ref` is a commit or any ref git resolves in the source repository;
use a commit hash (a moving branch name changes the freeze). `patch`: path in the bench folder to a `git apply`
diff of the tree at `ref`; if its header holds `# head: <40-hex sha>` it must equal the commit of `ref`.
`untracked`: path to a tar archive extracted over the tree (new files). `options`: algorithm options of this arm
(same keys as `algorithm_options`): the same tree with other options is another arm, sharing the snapshot. Variant
arms are usually the same `ref` with a patch or other options. The snapshots are read-only: never try to edit an arm in the cache; make a patch.

Cell (the first six keys required): `plant`, `emitter`, `sensor`, `actuator` (catalog names), `outdoor`
(`{constant_c: number}`, or `{steps: [{from_h: 0, c: number}, {from_h: hours, c: number}, ...]}`: the value of the
last step started, the first at 0 h), `setpoint` (`{daily: [{at: "HH:MM", c: number}, ...]}`, quoted times,
repeated every day), `mode` (`HEAT` default or `COOL`), `start` (`{learning_start: bootstrap | direct}`, default
`bootstrap`: SmartPI's learning start option, the hysteresis bootstrap or the direct start with measurement pulses),
`options` (algorithm options of this cell, e.g. a configured starting coefficient), `events` (timed service calls
and plant changes, below), `water` (a hot-water emitter fed by a boiler that pauses, section "Hot-water cells"),
`legacy` (`noise_stream_key`, `queue_marks_h`, `note`: the sensor noise stream and queue marks of the old
bench chain, to share its noise), `note`.

Options of a run: `algorithm_options`, then the arm's `options` and the cell's `options` on top; `config` mappings are
merged key by key; an option (or `config` key) set by both the arm and the cell is an error.

## Hot-water cells

An optional cell section `water` makes the emitter a hot-water radiator or floor fed by a boiler that can pause (HEAT
cells only; a cell without it behaves, and is specified and keyed, exactly as before). The plant's heater power is the
reference power `P_ref`; at delivery (after the emitter's pure delay, before its lags, which keep modelling the
residual heat release when the flow stops) the heat input is `P_ref x the actuator command x flow x g`.

```yaml
water:
  emitter: radiator              # radiator | floor
  supply_c: 55.0                 # flow setpoint of the boiler while the burner runs
  heat_lag_s: 120                # optional (120): burner on, boiler water -> supply_c, first order
  cool_tau_s: 900                # burner off: boiler water -> idle_c, first order
  idle_c: 20.0                   # optional (20)
  pump_during_pause: off         # on | off: flow in a pause (YAML booleans accepted)
  boiler: {kind: anticycle, run_min: 8, lockout_min: 10}
  # or {kind: vt_threshold, threshold_w: 800, other_load_w: 400, activation_delay_s: 120, min_off_s: 0 (optional)}
  sensor: {resolution_c: 0.5, min_interval_s: 30}      # optional, the defaults shown
```

- `flow` = 1 while the burner runs; in a pause 1 with `pump_during_pause: on`, else 0. `g` = the true output of the
  emitter at the boiler water temperature `T_w` and the room air: with `s = T_w - T_air`, `R = T_ref - 4 - 20`
  (`T_ref` 75 radiator / 45 floor), the mean excess `e` solves `e = s - 4 g`, `g = (e / R)^n` (`n` 1.3 radiator,
  1.1 floor); `g` = 1 at the reference supply, 0 when the water is not warmer than the room, no upper clamp.
  Not SmartPI's own law (exponent 1.2): the truth differs from what the product assumes.
- `anticycle`: burner on `run_min`, off `lockout_min`, repeating from t = 0, whatever the room does. `vt_threshold`:
  VT's central boiler: call = `P_ref x command + other_load_w >= threshold_w`; when it becomes true a timer of
  `activation_delay_s` starts and the boiler turns on only if the call still holds at its end; a call that falls turns
  it off at once (a new call starts a fresh delay); the burner runs while the boiler is on but not before `min_off_s`
  after it last stopped. The command is the thermostat's (the opening VT retains for a valve, the algorithm's on
  percent for a switch). The water starts at `idle_c` at t = 0.
- Entities of the simulated Home Assistant, string states: `sensor.vtbench_water` (the boiler water temperature at
  the boiler outlet, quantised to `resolution_c`, published on change at most every `min_interval_s`) and
  `binary_sensor.vtbench_heating_unavailable` (`on` while the burner is off).
- Recorded (`water.*` channels, one row per plant segment, the values in force during the segment that ends at
  `water.t`): `burner`, `flow`, `command` (the thermostat's), `temp` (boiler water), `sensor` (published value), `g`,
  `heat_w` (mean heat input, W); `record.water.burner_runs` = `[[start s, end s or null], ...]`. The report shows the
  water temperature, burner and flow, and heat input charts for such runs.
- SmartPI adapter option `water` (arm, cell or bench `algorithm_options`; only on a cell with a `water` section):
  `{curve: bool, emitter: radiator|floor, use_sensor: bool, heating_unavailable: bool}` (`curve` required), mapped to
  the plugin's per-thermostat keys with the simulated entity ids (`docs/smartpi_adapter.md`). `record.algorithm.water`
  holds the published hot-water block at the end (`mode`, `emitter`, `water_temperature`, `heat_output_factor`).

Timed events (cell `events`), sorted by time:
- service call `{at_h: hours >= 0, service: name, data: {..}, arms: [..], note}`: at that time the engine calls the
  algorithm's service, as a Home Assistant service call on the thermostat. `arms` (optional): only these arms make
  the call (a request against no request: two arms of the same tree, the event on one). Services: smartpi
  `request_calibration` (the plugin's `force_smartpi_calibration`, routed to the handler's
  `service_force_smartpi_calibration`); vt_tpi `start_auto_tpi_learning` (`reinitialise`, default true) and
  `stop_auto_tpi_learning`.
- plant change `{at_h, plant: {heater_power_factor, emitter_lag_factor, emitter_delay_factor, loss_factor}, note}`
  (at least one factor, positive): from that time the plant has the catalog plant's heater power, emitter lags,
  emitter pure delay and conductances to the outdoor (air and mass; the air-mass coupling is kept) times the
  factors. Factors are relative to the catalog entry, never to an earlier change. The state is kept; the commands
  still in the emitter delay deliver with the new power and arrive with the delay in force when they were applied
  (after a longer delay the last command goes on until the first later one arrives; after a shorter one a later
  command may overtake earlier ones, which are never delivered). The record's `truth` is the truth at the end of the
  run and `truth_timeline` (`[[t_s, a, b, emitter_first_moment_s], ...]`, one row at 0 and one per change) the truth
  in force; `model_accuracy` follows the timeline, `drift_time` measures the distance to the new truth. SmartPI's
  emitter lag (dead time + response time constant of its response model) is compared with the first moment (delay +
  lags): "emitter lag x 2" is `{emitter_delay_factor: 2, emitter_lag_factor: 2}`.
Same-instant order: plant changes, setpoint changes, services, before the sensor sample. Overrides, mode off/on and
restarts do not exist yet.

Evaluation sections (details and semantics: `docs/evaluation.md`):
- `metrics`: `<instance>: {function, params, note}`; values are addressed as `<instance>.<value name>`.
- `tables`: `<table>: {params}` of a table defined in the bench `metrics.py`.
- `rules`: `<name>: {kind: no_worse | gain | all_of, ...}`, see Rules below.
- `precondition`: list of `{kind: reference_value, value, at_most|at_least, in: any|all, cells}` or
  `{kind: table, table, check}`; if it fails there is no verdict.
- `validity`: `record_values: {arm: {record path: expected}}` and `identical_until: {event: {channel, above},
  ignore_channels: [...]}` (each variant run equals its reference run until its first event).
- `reported_cells`: cells computed but never judged (COOL cells are never judged anyway).
- `evaluation`: `max_violation_share` (default 0.10), `undetermined: floor | none` (default `floor`).

Minimal working bench (product handler; checked with `validate`, 2 arms x 1 cell x 4 seeds = 8 runs):

```yaml
name: example_two_arms
question: >
  Does the candidate arm regulate the slow room no worse than the baseline arm, and learn b closer to the truth?
algorithm: smartpi
source: vtherm_smartpi
reference_arm: baseline
arms:
  baseline: {ref: 4ef2c533ea}
  candidate: {ref: cd8df41f7a, note: next commit under test}    # or the same ref + patch: arms/candidate.patch
dependencies:
  vtherm_api: {ref: 4e37c6f05d279e0740eb0e7183166db98e331c73, import_root: src}
duration_h: 288
seeds: [2701, 2702, 2703, 2704]
clock: {start_local: "06:00"}
algorithm_options:
  home_position: [47.0, -30.0]
cells:
  slow_room_outdoor_10c:
    plant: two_node_slow_heavy_walls
    emitter: delay_70s_lag_520s
    sensor: precise_0p01_noise_0p02_heartbeat_10min
    actuator: switch_cycle_10min
    outdoor: {constant_c: 10.0}
    setpoint: {daily: [{at: "06:00", c: 20.0}, {at: "22:00", c: 18.0}]}
    start: {learning_start: bootstrap}
pilot: {cells: [slow_room_outdoor_10c], seeds: [2799], duration_h: 48}
metrics:
  b_accuracy: {function: model_accuracy, params: {parameter: b, from_h: 150, to_h: 288}}
  learning: {function: learning_timings}
  settled: {function: settled_regulation, params: {from_h: 150}}
  comfort: {function: comfort_grid_b, params: {from_h: 150, to_h: null}}
rules:
  b_closer: {kind: gain, value: b_accuracy.abs_rel_mean, condition: {below_reference_by: 0.01}, share: 1.0}
  rms_no_worse: {kind: no_worse, value: settled.rms, role: part}
  overshoot_no_worse: {kind: no_worse, value: comfort.overshoot, tolerance: {absolute: 0.10}, neutral: 0.15,
                       missing: not_judged, role: part}
  regulation: {kind: all_of, rules: [rms_no_worse, overshoot_no_worse]}
evaluation: {max_violation_share: 0.10, undetermined: floor}
```

A complete real bench (patched arms, tables, validity, precondition) is `slow_room_b_episode_cut`.
A vt_tpi bench (arm and cell options, a timed service, coefficient metrics) is `auto_tpi_kext_start_weight`; the TPI
probes, references and metric settings are in `docs/vt_tpi_adapter.md`. SmartPI start and calibration benches
(direct start, per-arm service calls, plant changes of the emitter, pulse and calibration metrics, bench tables for
what the grammar cannot express): `pulses_direct_start`, `calibration_by_pulses`.

## Catalog (`catalog/*.yaml`, one mapping per kind; names describe the physics)

- plants: `two_node_slow_heavy_walls` (two-node room, 1500 W, air + heavy walls, slow: a 0.037 C/min at full power);
  `two_node_mass_tau_3h_286h` (two-node room, 1500 W, heavy mass node, time constants 3.2 h and 286 h, a 0.045
  C/min); `one_node_light_tau_315min` (air node only, 1500 W, time constant 315 min, a 0.154 C/min).
- emitters: `delay_70s_lag_520s` (70 s pure delay then one 520 s first-order lag: electric convector class);
  `delay_170s_lag_340s`; `delay_300s_lag_1500s` (slow emitter); `delay_132s_lag_132s` (fast emitter);
  `delay_1200s_lags_1800s_7200s` (underfloor heating in a screed class, response first moment 2.8 h).
- sensors: `precise_0p01_noise_0p02_heartbeat_10min` (0.01 C resolution, +-0.02 C uniform noise, report on change at
  most every 30 s, 10 min heartbeat); `precise_0p01_no_noise_heartbeat_5min` (the same without noise, 5 min
  heartbeat); `coarse_0p1_noise_0p05_heartbeat_30min` (0.1 C, +-0.05 C uniform noise, reported on every change of its
  value, 30 min heartbeat).
- actuators: `switch_cycle_10min`, `switch_cycle_4min`, `switch_cycle_30min` (one on/off switch driven by the VT
  cycle scheduler; 30 min: long cycle of a slow emitter);
  `valve_whole_percent_cycle_10min`, `valve_whole_percent_cycle_30min` (kind `valve`: one linear valve, its opening is
  the share of the heater power; VT thermostat over a valve with its valve defaults: the command rounded to a whole
  percent, every change applied; optional `valve_min_change_percent` and `valve_min_period_min` = VT's regulation dpercent and period).
  Shaped valves (kind `valve`, same optional fields, plus the fields below) add what the valve does with the opening:
  `valve_trv_7_15_cycle_10min` (thermostatic radiator valve: no heat up to 7 % opening, 90 % of the heat at 15 %, full
  heat at 100 %: SmartPI's default two-slope curve), `valve_trv_7_15_cycle_30min` (the same valve, 30 min cycle),
  `valve_trv_10_22_cycle_10min` (10 % / 22 %),
  `valve_trv_7_15_backlash_1_cycle_10min` (the 7/15 valve with a 1 % mechanical play),
  `valve_linear_6_60_vt_remap_cycle_10min` (no heat up to 6 % opening, linear to full heat at 60 %; VT's opening remap
  set to min 6 / max 60), `valve_linear_6_60_cycle_10min` (the same valve with VT's default opening settings).

Valve chain, in this order (a plain valve has none of the fields, which are part of the run specification only when
set, so plain valve specs and entry hashes stay what they were):
1. VT thermostat: whole-percent command (`round(on_percent x 100)`, dpercent and period filters).
2. `min_opening_degree`, `max_opening_degree`, `opening_threshold`, `max_closing_degree` (whole percents; a setting left
   out keeps VT's default 0, 100, 0, 100): VT's `calculate_opening_closing_degree` then the valve's 0..100 clamp and
   rounding (replica `vt_opening_degree`, the physical opening sent to the valve; another rounding after the first).
   The underlying valve exposes the values in the private attributes SmartPI's valve check reads, and `_has_valve_control`
   as VT sets it (threshold != 0, max closing != 100, or a minimal/maximal degree listed).
3. `backlash_percent` (total play width, % of the stroke): classic backlash operator. The plug stays while the command
   stays within half the play of it; a command beyond drags it along half the play behind the command; command 0 closes
   it and command 100 opens it fully (hard stops); the plug starts closed.
4. `emission_curve`: points `[opening %, heat share %]`, first at opening 0, last at 100, openings strictly increasing,
   shares within 0..100 and not decreasing, piecewise linear: the share of the heater power that reaches the emitter at
   the plug position (the plant's power factor). Without it the share is the plug position (linear valve).
The realised power of a cycle that the algorithm receives stays the time-weighted opening VT retained (step 1), not the
heat share. A valve run records the moves of the valve (`valve.t`, `valve.command` = physical opening, `valve.plug`, `valve.heat`
channels, section below).

Engine support today: plant kinds `one_node`/`two_node`, actuator kinds `switch` and `valve` (VT's opening settings,
a play and an emission curve optional, no sleep mode; SmartPI and VT TPI both drive it), constant or stepped outdoor, daily
setpoint, timed plant changes. A valve run follows VT's `ThermostatOverValve` (`vt_replica/valve.py`: period gate
and 20 s deferred recalculation, whole-percent command filter) and the valve path of the cycle scheduler (command
applied at once inside the running cycle, realised power weighted over the cycle). A
new component = a new catalog entry (strict fields: `FIELDS` in `src/vtbench/catalog/__init__.py`) with a physical
name. Never edit an entry used by a frozen bench (it changes its freeze).

## Metrics, rules, bench-local metrics

Library metrics (`params` times in hours from the run start, `to_h: null` = end of run); channels a metric reads are
`grid.*` (1-min plant grid: `t, air, setpoint, energy_j`), `water.*` (cells with a `water` section, section "Hot-water cells"), `valve.*` (valve actuators only, one value per change of
the valve: `t` s, `command` physical opening sent to the valve %, `plug` plug position %, `heat` share of the heater
power reaching the emitter %; the first row is the closed valve at t = 0), `calc.*` (one value per algorithm calculation: `t, air,
published, setpoint, kp, ki, integral, u_ff, on_percent, integral_mode, a, b, u_cmd, u_p, in_deadband, in_core_band,
hvac_off, integral_hold_source, deadband_p_mode, b_history_len, b_windows_seen, b_windows_dropped, b_held,
b_ok_count`), `state.*` (`guard_cut`, `deadband_integral`), `record.*` (run record paths) and `reference.*` (values of
the bench's `references.json` for the run's cell). A channel that was not recorded is an error (`MissingChannel`),
never a NaN. SmartPI's `calc.*` values come from its published diagnostics where it publishes them, as rounded there
(`a`, `b`, `kp`, `ki`, `integral` to 6 decimals; `on_percent`, `u_ff`, `u_cmd`, `u_p` to 0.1 %); the others from
the internal probes declared in `INTERNAL_PROBES` (`docs/smartpi_adapter.md`, "Probes"). A value missing from an arm
stops the run with the arm and the key or attribute.

| Metric | Values | Needs |
|---|---|---|
| `model_accuracy` (`parameter` a\|b\|emitter_lag, `from_h`, `to_h`) | `abs_rel_mean, rel_mean, rel_std, final_rel, final_abs_rel, changes, published_share` (against the truth in force: `record.truth_timeline`; over the published part, NaN = not published) | `calc.t`, `calc.a`/`calc.b`/`calc.emitter_lag_s`, `record.truth.a`/`b`/`emitter_first_moment_s` |
| `drift_time` (`change_h`, `parameter`, `near`) | `stay_h, stay_censored_h, first_h, abs_rel_after, censored_h` | same as above |
| `learning_timings` (`published_channel`, `stage_end`, `response_model_channel`) | `first_published_h, first_published_censored_h, stage_end_h, stage_end_censored_h, stage_ended` (+ `response_model_*`) | `calc.t`, `calc.b_ok_count`, `record.algorithm.first_stable_h` (SmartPI start benches: `calc.values_kept`, `record.algorithm.learning_stage_end_h`, `calc.response_model_published`) |
| `settled_regulation` (`from_h`, `lag_min`, `deadband` (record path or number), `stage_end` (record path or null), `integral_terms` (false: no Ki x integral), ...) | `n_windows, abs_mean_err, mean_err, rms, p2p, shell_share, swing, crossings_per_h, cmd_std, mean_cmd, ki_integral_range, ki_integral_net` | `grid.*`, `record.setpoint_changes`, `record.algorithm.deadband_c`, `record.algorithm.first_stable_h`, `calc.t/on_percent/ki/integral` (defaults) |
| `comfort_grid_b` (`from_h`, `to_h`, `burn_in_h`, `cut_state` (null: no cuts), ...) | `overshoot, steady_error, lateness_min, cut_undershoot, n_cuts, n_rises` | `grid.t/air/setpoint`, `calc.t`, `state.<cut_state>` |
| `coefficient_tracking` (`channel`, `reference` (channel; default by channel: `calc.kext` -> `record.algorithm.reference.kext`, `calc.kint` -> `reference.kint_fixed_point`), `others` ({name: channel}; default for `calc.kint`: `best_regulation`, `analytic`), `band` 0.20, `from_h`, `to_h`) | `settle_h` (None: outside the band at the end), `settle_censored_h`, `min_ratio, max_ratio, final_ratio, abs_rel_mean, reference`; per other: `reference_<name>, final_ratio_<name>, abs_rel_mean_<name>` | `calc.t`, the channel, the references |
| `b_episode_counters` | `count, seen, dropped, dropped_share_overall, dropped_share_mean, seen_per_episode, cut_share, held_end` | `record.probes.estimator_state.end` |
| `pulse_comfort` (`kind` all\|learning\|calibration, `from_h`, `to_h`, `after_min`, `above_c`) | `count, heated, max_above_c, mean_above_c, max_below_c, mean_below_c, minutes_above` | `record.probes.pulses`, `grid.*` |
| `calibration_outcome` | `requested_h, start_delay_h, duration_h, outcome, pulses, applied_a, applied_b, applied_emitter_lag` | `record.probes.calibration` |
| `valve_moves` (`window` settled (default) \| span, `from_h`, `to_h` (span only); settled: the parameters of `settled_regulation`, `integral_terms` default false) | `n_windows, changes_per_h, travel_per_h, reversals_per_h, plug_moves_per_h, mean_opening, mean_heat` (changes of the physical opening per hour, sum of their sizes in % per hour, changes of direction per hour, plug moves per hour (None without `backlash_percent`), time-weighted physical opening %, time-weighted heat share %; median over the windows) | `valve.*` (+ the `settled_regulation` channels in settled mode) |
| `boiler_calls` (`from_h`, `to_h`, `short_s` 300) | `starts, short_starts, starts_per_day, on_share` (burner starts with a start time in the window; runs shorter than `short_s`, a run still on at the end is never short; share of the window the burner runs) | `record.water.burner_runs` |
| `opening_without_flow` (`from_h`, `to_h`) | `command_no_flow, command_flow, no_flow_share` (time-weighted mean thermostat command while there is no flow / while there is flow; share of the window without flow) | `water.*` |
| `heat_delivered` (`from_h`, `to_h`) | `energy_kwh, mean_w` (heat input to the emitter: heater power x command x flow x g, before the emitter's lags) | `water.t`, `water.heat_w` |
| `kept_values_accuracy` | `kept, kept_h, a_rel, b_rel, lag_rel, a_abs_rel, b_abs_rel, lag_abs_rel` (values kept by SmartPI's start readings against the truth in force) | `record.algorithm.start`, `record.algorithm.values_kept_h`, `record.truth_timeline` |

Regulation and comfort metrics are signed by the demand (COOL runs mirrored). Parameters of each function and their
defaults are in its docstring in `src/vtbench/metrics/library.py`.

Rules (per cell and per value; group value = mean over seeds; noise floor = range of the reference arm over seeds;
tolerance = `max(tolerance.absolute, tolerance.floor_factor x floor)`, default `max(0.01, 2 x floor)`):
- `no_worse`: `value` or `values`, `direction` (`lower_is_better` default | `higher_is_better`), `tolerance:
  {absolute, floor_factor}`, `neutral` (limit never stricter than it), `gross_factor`, `missing: violation |
  not_judged`, `missing_run_value`, `max_violation_share`, `cells`, `role`, `note`.
- `gain`: `condition` (required: `{below_reference_by: x}`, `{above_reference_by: x}` or `closer_to_zero`), `value(s)`,
  `share` (default 0.5 of the groups), `cells`, `role`, `note`.
- `all_of`: `rules: [names]` (members cannot be `all_of`), `role`, `note`.
- `role`: `guard` (a failure rejects; default of `no_worse`, `all_of`), `gain` (needed to adopt; default of `gain`),
  `part` (counts only through an `all_of`), `reported` (computed, not in the verdict).
- Verdicts: `ADOPT`, `REJECTED (failing guards)`, `NO GAIN`, `UNDETERMINED (add seeds)`, `NO VERDICT (precondition not
  met)`, `INVALID (validity)`. Adoption stays the owner's decision.

Bench-local metrics: a `metrics.py` in the bench folder (part of the evaluation freeze) registers
`@metric(name, requires=[channels or a callable of params])` functions `f(run, **params) -> dict` and
`@table(name)` functions `f(context, **params) -> dict` (all runs of the lot, records and metric values, not traces).
Import from `vtbench.metrics` (`metric`, `table`) and `vtbench.metrics.signals`; names may not clash with the library.
Use `run.channel("calc.b")`, `run.channel("record.truth.b")`, `run.duration_h`, `run.demand_signed(...)`. Then declare
the function in `metrics:` with `function: <name>`. Example: `slow_room_b_episode_cut/metrics.py`.

## Reference values

`vtbench reference <bench>` (vt_tpi benches) measures per cell, by short simulations of the cell's plant with the
reference arm (auto-TPI off, Kext at the plant's value, the cell's setpoint program, 120 h, the bench's seeds):
`kint_fixed_point` (reference 1: the Kint at which VT's own Kint windows leave the arm's Kint rule stationary, Kint
held fixed: median raw ratio 1 for the bounded-step rule, geometric mean of the bounded ratios 1 for the weighted-mean
rule; bisection on log Kint, 8 Kint values at most), `kint_best_regulation` (reference 2: the start of the lateness
plateau, the smallest Kint whose lateness after the setpoint rises is within 10 % of the minimal lateness, among the
Kint with overshoot <= 0.15 C, over a sweep of about 8 Kint around reference 1), `kint_min_lateness` (the Kint of
the minimal lateness, reported), `kint_analytic`, `kint_analytic_window` (indicators) and `kext_plant`. Method and what is real VT code:
`docs/vt_tpi_adapter.md`, section "Kint references". About 30 runs of 120 h (10 s each) with `--jobs 2`: run it as a
background task, one heavy job at a time.

- Output `<bench>/references.json`: `cells.<cell>.values` (the numbers the metrics read as `reference.<name>`) and
  `studies.<key>` (inputs, every evaluated Kint with its window ratio spread, the regulation curve, the search
  steps). Cells with the same physics and options share one study (same key). The file is hashed in the evaluation
  part of the freeze: refreeze after it changes (the runs stay valid, `eval` recomputes the metrics).
- Each run is a process of its own (at most `--jobs` at a time). A run whose process dies (exit code, signal, or
  still running after 30 min) gets an `error.json` with its exit code; the other runs of the batch finish, then the
  command stops (exit 1) listing the failures. Start it again to resume.
- Cache `<cache>/references/runs/<run key>/` (one folder per run: `record.json`, `trace.npz`, `run.log`; the key hashes
  the run specification, the snapshots, the simulation code and the environment): a command started again reads the
  finished runs back and recomputes the values (instant when every run is cached). Study results for inspection:
  `<cache>/references/studies/<study key>/result.json`.

## Outputs

- Run folder `<cache>/runs/<bench>/store/<run key>/`, linked from the lot as
  `<cache>/runs/<bench>/<freeze id>/<arm>/<cell>/seed_<n>`: `trace.npz` (arrays `grid_*`, `trace_*`,
  `calc` + `calc_fields`, `cycles` + `cycle_fields`), `record.json` (spec, truth, algorithm summary, probes, counters,
  `freeze_id` of the lot that made the run, arm snapshot, imports), `metrics.json` (metric values tagged with the
  evaluation id), `error.json` (a failed run: traceback; the run is not done), `key.json` (the run key and the inputs
  it hashes; `migrated_from` for a run moved by `migrate`).
- Lot folder: `runs.json` (run id -> run key), one link per run, `progress.jsonl` (append-only JSON lines: `start`, `worker_start`, `run_start`, `run_done` with
  `wall_s`, `total_s` and `peak_rss_mb` (the worker's peak resident memory so far), `run_failed`, `memory_low`,
  `run_interrupted`, `worker_exit`, `end`), `lot.json` (summary, `run_keys`, `freeze_ok_after`, `memory`: lowest available MB,
  largest sum of the workers' memory, peak per run; `stopped`, `interrupted`), `logs/worker_<i>_<arm>.log`.
- `<bench>/results/eval.json` (verdicts, validity, precondition, rules, groups, tables, `failed_runs`) and
  `eval.md` (verdicts, validity, precondition, rules per variant, group values, one section per bench table; it states
  the freeze and evaluation ids and whether the freeze was checked).
- `<bench>/report/` (lot) and `<bench>/report_pilot/` (pilot): the HTML report, section "Report".

## Report

A static page that opens from the disk (`file://`, any browser; no server, no network: uPlot 1.6.32 is vendored in
`src/vtbench/report/vendor/uplot/`, MIT, version and hashes in `SOURCE.txt`). Python writes data only, the page draws.

- Folder: `index.html`, `assets/` (page code and uPlot), `data/manifest.js` (`window.VTBENCH_MANIFEST`: bench,
  runs and their state, metric values, progress, provisional rules, final evaluation) and
  `data/<arm>__<cell>__seed_<n>.js` (one per finished run, about 50 KB for 288 h). Scripts assigning to a global,
  because a page opened from the disk cannot `fetch` JSON; every file is written atomically. Plus `report.html`: the
  same page in ONE self-contained file (CSS, uPlot with its licence, page code, manifest and every run's data inline;
  0.9 MB for the 16 runs of `slow_room_b_episode_cut`), a snapshot that loads nothing and never reloads.
- Live: `lot`/`pilot` install the page first, then rewrite the manifest and `report.html` after every progress event
  (a finished run first gets its data file). `index.html` reloads the manifest every 10 s while the lot runs and
  stops after its end.
- Viewing: a browser opening `index.html` from the disk (`file://`) follows the lot. An editor preview that writes
  the HTML text into a frame (VS Code "HTML Preview") cannot load the relative `assets/` and `data/` files: open
  `report.html` there, and reopen it to refresh (it re-renders only on a save in the editor, never on a file written
  by the lot). Live view in the editor's built-in browser (VS Code Simple Browser) or a host browser through the
  forwarded port: `vtbench report <bench> --serve` (add `--pilot` for the pilot), then open `http://127.0.0.1:8765/`;
  a foreground command for the owner's terminal, never detached by an agent.
  Progress shows done / failed / running / waiting runs, elapsed time and an estimate of the time left. A failure of
  the report prints a warning and never stops the lot.
- Content: progress; setup (question, arms, cells); verdict from `results/eval.json` when it belongs to the same
  freeze, else a PROVISIONAL rule table (the evaluator's rule code on the runs done so far; validity, precondition
  and bench tables only come from `vtbench eval`); groups (per cell, one strip per metric value: a dot per seed, the
  arm's mean, the reference's range over the seeds as the noise-floor band); runs (a cell and seed, arms overlaid:
  room temperature and setpoint, heater command and realised power, then the algorithm's charts against the plant's
  values: SmartPI a and b, TPI Kext and Kint; synchronised cursors, drag to zoom every chart, double click to zoom
  out); run table (status, time, calculations, worker peak memory, error).
- Reduction: 600 time buckets per run (runs of the same duration share them, so arms overlay); per bucket the lowest
  and highest value in time order (temperatures, learned values: extremes kept) or the time-weighted mean (heater).
- `vtbench report <bench>` rebuilds it (no simulation): after `eval`, for an old lot, or after a tool update.

## Rules for agents

- ONE heavy job at a time on the machine (8 GB RAM): a `lot`, a `pilot`, a long `run`, or a full pytest
  suite. Never start a second beside it, and never beside simulations from another repository.
- Run `lot` (and long `pilot`/`run`) as a background task of the session (`run_in_background`), then do nothing
  else heavy and DO NOT POLL it: wait for the completion notification. Read `lot.json` / the summary line afterwards.
  Give the owner the path of the live report printed at the start; the owner watches the page, the agent does not.
- Memory: a lot stops by itself when the machine's available memory falls under `--min-free-mb` (1500 MB): workers
  killed, their runs left undone. Rerun `lot` with fewer `--jobs` (it resumes); never lower the floor to push through.
  Detached `setsid nohup` only if the run must outlive the session, and say so.
- Never edit a frozen bench (`bench.yaml`, patches, `metrics.py`) after a lot without refreezing, and say what
  changed (run inputs: new lot; evaluation only: same runs). Never edit files under `<cache>/arms/` or the run folders.
- Declare before running: question, arms, rules and tolerances go in `bench.yaml` before the lot; one question
  per bench.
- Naming: clear descriptive names for benches, arms, cells, metrics and rules (`b_episode_cut_25pct`,
  `slow_room_outdoor_10c`), never codes or ids like `b6`, `V`, `CR25` (old codes: `docs/legacy_names.md`).
- Privacy: no personal names, no room nicknames, no Home Assistant entity ids or real device names in the tool, its
  catalog, benches that may be committed, docs or commit messages. Catalog names describe physics.
- Commits are allowed in this repository (a hook pushes). Never commit `<cache>` data. Run the tests once after a
  change to the tool: `<venv>/bin/python -m pytest -q` (about 1-2 min).
- The repository is public: no machine-specific paths either (write `<venv>`, `<cache>`, `/path/to/...`).

## Common errors

| Message | Cause and fix |
|---|---|
| `<file>: unknown keys [...]` / `missing keys [...]` | typo or missing key in a strict mapping; the message names the section |
| `machine configuration not found: <path>` | create `~/.config/vtbench/config.yaml` (Setup) |
| `repository 'X' is not declared in the machine configuration` | add the repository under `repositories:` |
| `ref 'X' is not a commit` | the ref does not exist in that clone (fetch it, or use a full hash) |
| `patch made on <sha>, arm ref resolves to <sha>` | the patch header `# head:` differs from `ref`: set `ref` to that commit |
| `git apply <patch> failed` | the patch does not apply to the tree at `ref` |
| `import isolation FAILED` / `loaded from ... (expected under ...)` | an arm imports code from outside its snapshot (e.g. a copy installed in the venv): fix the environment, not the bench |
| `unknown plant 'X' (known: [...])` (also emitter, sensor, actuator) | catalog name typo; seen at `freeze`/`pilot`/`run`, not at `validate` |
| `freeze MISMATCH ... the lot does not start` | listed differences changed since `freeze`: refreeze (see Workflow) |
| `no freeze recorded and no --runs folder given` | run `freeze` (and the lot) first, or `eval --runs DIR` |
| `bench metrics.py redefines library names` / `unknown metric 'X'` | function name typo, not defined in `metrics.py`, or a bench metric reusing a library name |
| `value 'x.y' is not <metric instance>.<value name> of a declared metric` | the rule names a metric instance that is not in `metrics:` |
| `run ...: channels not recorded: ...` (`MissingChannel`) | the arm/handler does not record the channel the metric needs: pick another metric or channel param |
| `smartpi options [...] are unknown` / `unknown SmartPI plugin options` / `learning start is set by the cell` | not an option of the adapter (`name`, `home_position`, `config`), not a plugin option key, or a learning start given outside the cell |
| `the smartpi adapter has only the handler mode 'product'` | the description names another `handler` (the old `legacy_bench_replica` was removed): delete the key |
| `arm X: SmartPI's published diagnostics have no 'block.key'` / `arm X: SmartPI has no 'path' (internal probe 'name')` | the arm's SmartPI lacks a value the probes read (an older or newer tree): adapt `smartpi.py` (`INTERNAL_PROBES` or the published keys), never default it silently |
| `unknown VT configuration keys [...] for this arm` / `... are set by the cell's actuator` / `... are required` | vt_tpi `config`: a key this VT tree does not have (an option newer than the arm), a cycle or minimal delay key, or a missing `tpi_coef_int`/`tpi_coef_ext`; seen at the first run (pilot), not at `validate` |
| `option 'x' is set by both the arm and the cell` | the same option in an arm's and a cell's `options`: keep it in one place |
| `channel 'reference.kint_fixed_point' is not recorded (no reference value for this cell: run vtbench reference ...)` | a vt_tpi bench tracks Kint without `references.json`: run `vtbench reference <bench>`, then refreeze |
| `reference: the Kint fixed point could not be bracketed ...` | the window ratio did not change side of 1 within 8 Kint values (no windows at all in the program?): check the cell's setpoint program has rises |
| `algorithm 'x' has no service 'y'` / `unknown data keys` | a cell event naming a service the adapter does not offer |
| `a lot needs duration_h, seeds: not given` | `validate` requires the lot inputs |
| `... is a run folder of the old layout: run 'vtbench migrate' first` | a lot made before the run store: `vtbench migrate <bench>` (current freeze only) |
| `no freeze recorded ...: nothing removed` | `clean` without `freeze.json`: freeze first, or `clean --all` |
| `N failed` / `N missing` in the `eval` summary line | failed or absent runs (validity fails): see `error.json`, rerun `lot` (resumes) |
| `STOP: available memory ... under the floor` | the machine ran short of memory (other jobs, too many workers): rerun `lot` with fewer `--jobs`; it resumes |
| `no freeze recorded: give --pilot or --runs DIR` (`report`) | no lot to report: `vtbench report <bench> --pilot`, or freeze and run the lot |
| `warning: progress listener failed on ...` | the live report could not be written (the lot goes on): `vtbench report <bench>` afterwards |
| the page shows "data/manifest.js could not be read" | no report data yet: the lot has not started, or run `vtbench report <bench>` |

## Adding an algorithm adapter

An adapter lives in `src/vtbench/algorithms/` (`base.py` defines `AlgorithmAdapter`: `name`, `import_check` = arm
package and modules to import, `calc_states`, `services` (timed event services and their data), `source_files` (its
own modules: part of the freeze of its benches only), `dependency_packages`, plus `options()`, `create_handler()` and
the recorded channels as in `smartpi.py` or `vt_tpi.py`; the module's `CALC_FIELDS` names the calculation channels,
which `validate` checks the identity channels against). `product_handler.py` drives any handler through the
`vtherm_api` handler contract (a plugin factory, or VT's built-in handler as `vt_tpi.py` does); private algorithm names
stay in the adapter module only. Register the module in `all_adapters()` of `base.py`. Add its report charts to
`ALGORITHM_CHARTS` in `src/vtbench/report/channels.py` (series of recorded channels, labels, units, the plant's
reference values; report code, not part of a freeze id). Follow
`docs/smartpi_adapter.md` / `docs/vt_tpi_adapter.md` (what is real product code, what is simulated, probes) and add
tests in `tests/`. Anything the product needs that VT or Home Assistant does not provide in the simulation must fail
loudly (a stand-in raising), never be invented.
