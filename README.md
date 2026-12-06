# vtherm_bench

Closed-loop simulation bench for Versatile Thermostat proportional algorithms: the SmartPI plugin and VT's built-in
TPI with its auto-TPI learning.

A bench is a description file (arms, cells, timed events, seeds, metrics, rules). The tool snapshots the arm trees, runs the
simulations in a process pool, freezes and checks every input, evaluates the rules and writes a static HTML report that
can be followed while a lot runs.

Status: under construction.

Agents: read `AGENTS.md` first (usage guide: workflow, commands, `bench.yaml` reference, rules, common errors).

## Install

The simulation imports the arm trees, so the venv must match the environment of the reference results bit for bit.
`environment/requirements-frozen.txt` is that exact package set; install it without dependency resolution:

```sh
python3.14 -m venv ~/.venvs/vtbench          # <venv>: any folder
<venv>/bin/pip install --no-deps -r environment/requirements-frozen.txt
<venv>/bin/pip install --no-deps -e .
```

Machine configuration (outside the repository), `~/.config/vtbench/config.yaml` or the path in `VTBENCH_CONFIG`:

```yaml
repositories:
  vtherm_smartpi: /path/to/vtherm_smartpi
  vtherm_api: /path/to/vtherm_api
  versatile_thermostat: /path/to/versatile_thermostat   # arms of the vt_tpi algorithm
cache_dir: ~/.cache/vtbench
```

## Commands

```sh
vtbench validate <bench>        # check the description file (lot inputs, catalog names, options, events, metrics, rules)
vtbench snapshot <bench>        # build the arm and dependency snapshots, check import isolation
vtbench pilot <bench>           # run the pilot set of the description (outside the frozen lot, always rerun)
vtbench freeze <bench>          # record freeze.json; --check compares a fresh computation with it
vtbench lot <bench> [--jobs 3]  # run the frozen lot (refuses on a freeze mismatch, checks again after; resumes);
                                # live HTML report in <bench>/report/; stops under --min-free-mb of free memory
vtbench eval <bench>            # evaluate the lot: results/eval.json and results/eval.md in the bench folder
vtbench report <bench> [--pilot | --runs DIR] [--out DIR] [--serve [--port 8765]]
                                # rebuild the HTML report from the run data (no simulation); --serve: serve the
                                # report folder over HTTP on this machine instead (foreground, Ctrl-C to stop)
vtbench reference <bench> [--cell C] [--jobs 2]
                                # measure the reference values of the cells (vt_tpi: Kint references) by short
                                # simulations into <bench>/references.json (part of the evaluation freeze)
vtbench clean <bench> [--all]   # remove the pilot, the lots of other freezes and the stored runs the current
                                # freeze does not use (--all: everything; without a freeze it refuses unless --all)
vtbench migrate <bench>         # move the runs of the current freeze's lot (layout before the run store) into
                                # the run store, unchanged
vtbench run <bench> --arm A --cell C --seed N [--hours H] [--out DIR]
                                # one run in this process: trace.npz + record.json
vtbench diff-traces <old runs/KEY.json> <new run dir> [--until-h H]
                                # bit-for-bit comparison with a run of the old bench chain (--until-h: a prefix)
vtbench diff-runs <run dir> <run dir> [--ignore PATH ...]
                                # bit-for-bit comparison of two runs of this tool (PATH: dotted record path left
                                # out, e.g. the arm name when two arms must run alike)
```

The commands run in the foreground; a lot is meant to run as a background task of the session that launched it.
`lot` and `pilot` start persistent worker processes (one arm per worker, imports paid once, `--jobs` of them,
`OMP_NUM_THREADS=1`), longest runs first. Run data: `<cache>/runs/<bench>/store/<run key>/` (`trace.npz`,
`record.json`, `metrics.json`, or `error.json` for a failed run, and `key.json`), keyed by the run's own inputs
(resolved run specification, catalog entries, arm and dependency snapshots, simulation code, environment), linked
from the lot folder `<cache>/runs/<bench>/<freeze id>/<arm>/<cell>/seed_<n>`, with `runs.json` (run keys),
`progress.jsonl` (append-only events), `lot.json` (summary) and the worker logs beside. A run already done in the
store is skipped: an interrupted lot resumes where it stopped, and a bench that gains seeds, cells or arms runs only
the new runs (a change of simulation code or environment reruns everything). The pilot goes to `<cache>/runs/<bench>/pilot/`.
A run of 288 simulated hours takes up to about 10 min (SmartPI arms that run the room model identification jobs).

The freeze has two parts (`freeze.json`): the run inputs (description without its evaluation sections, arm files,
snapshots, catalog entries, simulation code (not the command line, the run orchestration in `runner/` nor the
report), environment), whose hash is the freeze id naming the run data, and the
evaluation inputs (evaluation sections, the bench's `metrics.py`, metric and evaluation code). Changing a rule after a
lot needs a refreeze (logged in `evaluation_changes`), not new runs. Evaluation grammar, metrics and outputs:
`docs/evaluation.md`.

Report: `vtbench lot` and `vtbench pilot` write a static HTML page in the bench folder (`report/index.html`,
`report_pilot/index.html`) that opens from the disk without a server and follows the lot while it runs (the page
reloads its data every 10 s): progress and time left, setup, verdict (final from `results/eval.json`, else a
provisional rule table), the spread of each metric value over the seeds per arm, and the charts of every run with the
arms overlaid. Python writes only data (`data/manifest.js`, one `data/<run>.js` per finished run); the page draws with
uPlot. The same page is also written as one self-contained file, `report.html` (every asset and run inline, a
snapshot), for viewers that cannot load relative files, such as an editor preview; `vtbench report <bench> --serve`
serves the folder on `http://127.0.0.1:8765/` for a live view in any browser. Details: `AGENTS.md`, section "Report".

How an arm is driven: the tool creates the arm's own plugin handler with its `vtherm_api` factory and drives it
through the plugin contract with a simulated VT thermostat runtime and Home Assistant stand-ins (description field
`handler`: `product`, the only mode). What is product code and what is simulated: `docs/smartpi_adapter.md`.

`algorithm: vt_tpi` drives VT's own `TPIHandler` (TPI algorithm and auto-TPI learning manager) of the arm's
`custom_components/versatile_thermostat` the same way, with the configuration given as VT configuration keys:
`docs/vt_tpi_adapter.md`.

Options and timed events. `algorithm_options` apply to every run; an arm may add `options` (the same tree with other
options is another arm) and a cell may add `options` (a configured coefficient per cell); `config` mappings merge key
by key, and a key set by both an arm and a cell is an error. A cell's `events` are timed service calls on the
thermostat, `{at_h, service, data, arms, note}` (`arms`: only these arms make the call; vt_tpi:
`start_auto_tpi_learning`, `stop_auto_tpi_learning`; smartpi: `request_calibration`), and timed plant changes,
`{at_h, plant: {heater_power_factor, emitter_lag_factor, emitter_delay_factor, loss_factor}, note}` (factors relative
to the catalog plant; the record's `truth_timeline` follows them); at the same instant the plant changes come first, then
the setpoint changes, the service calls, and the sensor sample last.

## Layout

- `catalog/`: named physical components (plants, emitters, sensors, actuators), YAML.
- `src/vtbench/simulation/`: the engine (clock, event queue, thermal plant, emitter delay line, sensor, programs,
  timed events, VT replica and thermostat runtime, Home Assistant stand-ins, event loop, recorder).
- `src/vtbench/algorithms/`: algorithm adapters; `product_handler.py` drives a plugin handler through the contract;
  `smartpi.py` holds every private SmartPI name (`docs/smartpi_adapter.md`), `vt_tpi.py` every private VT TPI name
  (`docs/vt_tpi_adapter.md`).
- `src/vtbench/runner/`: lot orchestrator and worker processes.
- `src/vtbench/metrics/`: metrics library (pure functions of the recorded channels) and the registry of bench metrics.
- `src/vtbench/evaluation/`: evaluation sections of the description, rules, validity, verdicts, `eval.json`/`eval.md`.
- `src/vtbench/report/`: the HTML report: data writer (`data.py`: reduction of the channels to time buckets),
  charts of each algorithm (`channels.py`), the page (`static/`), uPlot vendored (`vendor/uplot/`, MIT, `SOURCE.txt`).
- `docs/legacy_names.md`: codes of the old bench chain and their names here.
- `docs/validation.md`: how the engine was checked against the old bench chain (bit-identity results).

Tests: `<venv>/bin/python -m pytest -q`.

## License

Apache License 2.0 (`LICENSE`). The vendored uPlot keeps its MIT licence beside its files
(`src/vtbench/report/vendor/uplot/LICENSE`).
