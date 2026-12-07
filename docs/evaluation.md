# Evaluation: metrics, rules, verdicts

`vtbench eval <bench>` reads the runs of the lot, computes (or reuses) the metric values of each run, and writes
`results/eval.json` and `results/eval.md` in the bench folder. The method it implements is the bench workflow of the
algorithm repository (declare first, freeze, noise floor, tolerances never below twice the floor, HEAT decides).

## Metrics

A metric instance of the description names a function and its parameters:

```yaml
metrics:
  b_accuracy: {function: model_accuracy, params: {parameter: b, from_h: 150, to_h: 288}}
  comfort_settled: {function: comfort_grid_b, params: {from_h: 150, to_h: null}}
```

Each function returns named values for one run; a value is referred to as `<instance>.<name>`
(`b_accuracy.abs_rel_mean`). The worker computes them at the end of each run (`metrics.json`, tagged with the
evaluation id); `eval` computes them again from the traces when the evaluation inputs changed (`--recompute`: always).
Each function declares the channels it reads (`src/vtbench/metrics/run_data.py`: `grid.*`, `valve.*`, `calc.*`, `state.*`,
`record.*`, `reference.*`); a channel that was not recorded is an error, never a NaN. `reference.<name>`: a value of
the bench's `references.json` for the run's cell (written by `vtbench reference`; hashed in the evaluation part of the
freeze, so new reference values keep the runs and change the evaluation id).

Library (`src/vtbench/metrics/library.py`):

| Function | Values |
|---|---|
| `model_accuracy` | time-averaged \|rel\| and signed rel of a published parameter (`a`, `b`, `emitter_lag`) against the plant truth in force, its noise (std), final rel, number of published changes, share of the window where a value is published (the other values over that part) |
| `drift_time` | hours after a plant change until the published parameter stays within 10 % of the new truth (`stay_censored_h`: the hours left when never), first entry, mean \|rel\| after |
| `learning_timings` | hours to the first published learned value, to the end of the learning stage (`stage_ended` 1/0), to the first published response model (channel given by the bench); censored versions (never = run duration) |
| `settled_regulation` | settled windows after setpoint changes: \|mean error\|, mean error, RMS, peak to peak, shell share, swing, slow crossings, command spread, Ki x integral drift (median over the windows), window count. Params for algorithms without these notions: `deadband` (record path or a number), `stage_end` (record path, or null: windows from `from_h`), `integral_terms: false` (Ki x integral values None) |
| `comfort_grid_b` | in a time window: mean overshoot of the setpoint rises, steady error, median lateness, cut undershoot after guard cuts (`cut_state: null`: no cut values) |
| `coefficient_tracking` | an applied or learned coefficient (`channel`, e.g. `calc.kext`) against a reference value (`reference`: a record path or a bench reference; defaults: `calc.kext` against `record.algorithm.reference.kext`, `calc.kint` against `reference.kint_fixed_point`): hours until it stays within `band` (default 20 %) of the reference (`settle_h`, None if outside at the end; `settle_censored_h` = run length then), min, max and final ratio, time-averaged \|ratio - 1\| (`abs_rel_mean`), the reference value; `others` (`{name: channel}`, default for `calc.kint`: `best_regulation`, `analytic`) add `reference_<name>`, `final_ratio_<name>`, `abs_rel_mean_<name>` |
| `b_episode_counters` | passive (b) episodes of an estimator that logs them: windows seen and dropped, shares |
| `pulse_comfort` | measurement pulses (all, of the learning stage or of a calibration): count, heated, depth above and below the setpoint, minutes above setpoint + 0.3 C (probe `pulses`) |
| `calibration_outcome` | calibration request: delay to its start, duration, outcome, pulses, what was applied (probe `calibration`) |
| `valve_moves` | moves of a valve actuator per hour over the settled windows (`window: settled`, the windows of `settled_regulation`) or over one span (`window: span`, `from_h`, `to_h`): changes of the physical opening (after VT's opening remap), sum of their sizes, changes of direction, plug moves after the mechanical play (None without play), time-weighted physical opening and heat share; median over the windows. Reads the `valve.*` channels (`t`, `command`, `plug`, `heat`: one row per change of the valve), recorded by every valve run |
| `kept_values_accuracy` | values kept by the start readings (a, b, emitter lag) against the truth in force when kept |

Temperatures of the regulation and comfort metrics are signed by the demand (a COOL run is mirrored).

A bench folder may hold `metrics.py`: its `@metric(name, requires=[...])` functions add per-run metrics, its
`@table(name)` functions compute bench tables from all the runs (records and metric values, not the traces), shown in
`eval.json` under `tables` and usable by a precondition. The file is part of the evaluation freeze.

## Groups, floor, tolerance

A rule is judged per cell (all HEAT cells not listed in `reported_cells`, or the rule's own `cells`) and per value.
Group value: mean over the seeds of the run values present. Noise floor: range of the reference arm over the seeds.
Tolerance: `max(tolerance.absolute, tolerance.floor_factor x floor)`, by default `max(0.01, 2 x floor)`.

## Rules

```yaml
rules:
  b_noise_no_worse: {kind: no_worse, value: b_accuracy.rel_std}
  comfort_overshoot: {kind: no_worse, values: [comfort_early.overshoot, comfort_settled.overshoot],
                      tolerance: {absolute: 0.10}, neutral: 0.15, gross_factor: 2.0, missing: not_judged, role: part}
  rel_b_lower: {kind: gain, value: b_accuracy.abs_rel_mean, condition: {below_reference_by: 0.01}, share: 1.0}
  regulation: {kind: all_of, rules: [comfort_overshoot, ...]}
```

- `no_worse`: limit `reference + tol` (`direction: lower_is_better`, default) or `reference - tol`
  (`higher_is_better`); with `neutral`, never stricter than it. Violation: beyond the limit; gross: worse than the
  reference by more than `gross_factor x tol`. Fails when more than `max_violation_share` (default 10 %) of the
  judged groups violate it, or on a gross violation. `missing: violation` (default) or `not_judged`;
  `missing_run_value` replaces a missing run value before the mean (for example no cut: undershoot 0).
- `gain`: reached when the variant gains in at least `share` of the groups (`below_reference_by: x`,
  `above_reference_by: x`, `closer_to_zero`).
- `all_of`: passes when all its member rules pass.
- `role`: `guard` (default of `no_worse` and `all_of`: a failure rejects), `gain` (default of `gain`: needed to adopt),
  `part` (only through an `all_of`), `reported` (computed, not in the verdict).
- `evaluation.undetermined: floor` (default): a group within the noise floor of its limit is undetermined, and a rule
  whose outcome would change with it is UNDETERMINED (add seeds); `none`: plain comparisons.

## Validity, precondition, verdict

- Validity (rule A): every run of the lot present without error; every module of the arm package and of the
  dependencies imported from the frozen snapshots (checked in the worker after each run); `record_values` read back
  per arm; `identical_until`: each variant run equals its reference run (every calculation channel but the ignored
  ones) until its first declared event.
- Precondition: `reference_value` (a reference group value at most / at least a bound, in any or all cells) and
  `table` (a boolean of a bench table). When it fails there is no verdict.
- Verdict per variant: `INVALID (validity)`, `NO VERDICT (precondition not met)`, `REJECTED (failing guards)`,
  `UNDETERMINED (...)`, `ADOPT (all rules pass)` or `NO GAIN (gains not reached)`. Adoption stays the owner's decision.

## In the report

While a lot runs, the HTML report (`AGENTS.md`, section "Report") applies the same rule code (`rules.py`) to the
metric values of the runs done so far and shows the statuses as a provisional table: groups with missing seeds use the
seeds present, and validity, precondition and bench tables are not computed. The verdict comes only from
`vtbench eval`; the page shows it once `results/eval.json` belongs to the same freeze (`vtbench report` refreshes it).

## Acceptance

The bench `slow_room_b_episode_cut` reproduced the evaluation of the old bench it was ported from, on runs of the
bench replica of the old chain (since removed): every value of the old `eval.json` was equal, bit for bit, to its
counterpart in the new one. The bench now drives its arms through the product handler.
