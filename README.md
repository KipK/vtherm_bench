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
```

Tests: `~/.venvs/vtbench/bin/python -m pytest -q`.
