# vtherm_bench

Closed-loop simulation bench for Versatile Thermostat proportional algorithms.

A bench is a description file (arms, cells, events, seeds, metrics, rules). The tool snapshots the arm trees, runs the
simulations in a process pool, freezes and checks every input, evaluates the rules and writes a static HTML report that
can be followed while a lot runs.

Status: under construction.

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

## Commands (so far)

```sh
vtbench validate <bench>        # check the description file
vtbench snapshot <bench>        # build the arm and dependency snapshots, check import isolation
vtbench freeze <bench>          # record freeze.json; --check compares a fresh computation with it
vtbench run <bench> --arm A --cell C --seed N [--hours H] [--out DIR]
                                # one run in this process: trace.npz + record.json
vtbench diff-traces <old runs/KEY.json> <new run dir>
                                # bit-for-bit comparison with a run of the old bench chain
```

`run` puts the arm snapshot and the dependency import roots first on the import path; set `OMP_NUM_THREADS=1`.
A run of 288 simulated hours takes about 85 s.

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
- `docs/legacy_names.md`: codes of the old bench chain and their names here.

Tests: `~/.venvs/vtbench/bin/python -m pytest -q`.
