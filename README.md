# vtherm_bench

Closed-loop simulation bench for Versatile Thermostat proportional algorithms.

A bench is a description file (arms, cells, events, seeds, metrics, rules). The tool snapshots the arm trees, runs the
simulations in a process pool, freezes and checks every input, evaluates the rules and writes a static HTML report that
can be followed while a lot runs.

Status: under construction.

Agents: read `AGENTS.md` first (usage guide: workflow, commands, `bench.yaml` reference, rules, common errors).

## Install

The simulation imports the arm trees, so the venv must match the environment of the reference results bit for bit.
`environment/requirements-frozen.txt` is that exact package set; install it without dependency resolution:

```sh
python3.14 -m venv ~/.venvs/vtbench
~/.venvs/vtbench/bin/pip install --no-deps -r environment/requirements-frozen.txt
~/.venvs/vtbench/bin/pip install --no-deps -e .
```

Machine configuration (outside the repository), `~/.config/vtbench/config.yaml` or the path in `VTBENCH_CONFIG`:

```yaml
repositories:
  vtherm_smartpi: /path/to/vtherm_smartpi
  vtherm_api: /path/to/vtherm_api
cache_dir: ~/.cache/vtbench
```

## Commands

```sh
vtbench validate <bench>        # check the description file (runs, metrics, rules)
vtbench snapshot <bench>        # build the arm and dependency snapshots, check import isolation
vtbench pilot <bench>           # run the pilot set of the description (outside the frozen lot, always rerun)
vtbench freeze <bench>          # record freeze.json; --check compares a fresh computation with it
vtbench lot <bench> [--jobs 3]  # run the frozen lot (refuses on a freeze mismatch, checks again after; resumes)
vtbench eval <bench>            # evaluate the lot: results/eval.json and results/eval.md in the bench folder
vtbench clean <bench> [--all]   # remove the pilot and the run data of other freezes (--all: everything)
vtbench run <bench> --arm A --cell C --seed N [--hours H] [--out DIR]
                                # one run in this process: trace.npz + record.json
vtbench diff-traces <old runs/KEY.json> <new run dir>
                                # bit-for-bit comparison with a run of the old bench chain
vtbench diff-runs <run dir> <run dir>
                                # bit-for-bit comparison of two runs of this tool
```

The commands run in the foreground; a lot is meant to run as a background task of the session that launched it.
`lot` and `pilot` start persistent worker processes (one arm per worker, imports paid once, `--jobs` of them,
`OMP_NUM_THREADS=1`), longest runs first. Run data: `<cache>/runs/<bench>/<freeze id>/<arm>/<cell>/seed_<n>/`
(`trace.npz`, `record.json`, `metrics.json`, or `error.json` for a failed run), with `progress.jsonl` (append-only
events), `lot.json` (summary) and the worker logs beside. A run already recorded under the current freeze id is
skipped, so an interrupted lot resumes where it stopped. The pilot goes to `<cache>/runs/<bench>/pilot/`.
A run of 288 simulated hours takes about 85 s (legacy bench replica) to 10 min (product handler with the room model
identification jobs).

The freeze has two parts (`freeze.json`): the run inputs (description without its evaluation sections, arm files,
snapshots, catalog entries, simulation code, environment), whose hash is the freeze id naming the run data, and the
evaluation inputs (evaluation sections, the bench's `metrics.py`, metric and evaluation code). Changing a rule after a
lot needs a refreeze (logged in `evaluation_changes`), not new runs. Evaluation grammar, metrics and outputs:
`docs/evaluation.md`.

How an arm is driven (description field `handler`): `product` (default) creates the arm's own plugin handler with
its `vtherm_api` factory and drives it through the plugin contract with a simulated VT thermostat runtime and Home
Assistant stand-ins; `legacy_bench_replica` reproduces the old bench chain (SmartPI built by the bench, handler
replica). What is product code and what is simulated: `docs/smartpi_adapter.md`.

## Layout

- `catalog/`: named physical components (plants, emitters, sensors, actuators), YAML.
- `src/vtbench/simulation/`: the engine (clock, event queue, thermal plant, emitter delay line, sensor, programs,
  timed events, VT replica and thermostat runtime, Home Assistant stand-ins, event loop, recorder).
- `src/vtbench/algorithms/`: algorithm adapters; `product_handler.py` drives a plugin handler through the contract;
  `smartpi.py` holds every private SmartPI name (`docs/smartpi_adapter.md`).
- `src/vtbench/runner/`: lot orchestrator and worker processes.
- `src/vtbench/metrics/`: metrics library (pure functions of the recorded channels) and the registry of bench metrics.
- `src/vtbench/evaluation/`: evaluation sections of the description, rules, validity, verdicts, `eval.json`/`eval.md`.
- `docs/legacy_names.md`: codes of the old bench chain and their names here.

Tests: `~/.venvs/vtbench/bin/python -m pytest -q`.
