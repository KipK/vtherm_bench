# Validation history

How the simulation engine was checked against the bench chain it replaces, and what each check proved. The old chain
was a set of per-bench Python harnesses driving SmartPI through a replica of the VT/handler glue; its lots are the
reference data of the checks below. Old codes map to the names of this tool in `legacy_names.md`.

## Engine against the old chain (SmartPI 0f91763, slow two-node room, switch, 288 h)

- The 16 runs of the old lot `slow_room_b_episode_cut` (2 arms x 2 cells x 4 seeds) rerun with this engine and the
  old glue replica: 16/16 bit-identical (one-minute grid of air temperature, setpoint and energy; every calculation row,
  24 channels; summary values including the b windows and the estimator state).
- The evaluation of that lot through the generic evaluator and a bench-local `metrics.py`: every one of the 1055 values
  of the old evaluator's output equal bit for bit, same verdict (only names differ: arms, cells, run keys, rules).
- The old chain set up SmartPI with a few injections (compatibility shims, observers, a subclass, stubbed modules).
  Each was traced at 0f91763. Inert ones were dropped. Active ones were reproduced as the product does them.

## Product handler mode

- Driving the arm's own plugin handler through the `vtherm_api` factory gave traces bitwise equal to the replica on a
  288 h bslow run. In that run, the room model and the timing of the queued fits made no difference.
- The replica was then removed. In product mode, the bslow pilot (2 runs) has the same plant trace, switch and cycles
  as the replica lot. Recorded values differ only by the rounding of the published diagnostics, which are now the probe
  source (for example b mean relative error 0.285193 -> 0.285327).

## New physics ported from the old chain

- Five old 480 h runs, rerun in product mode: switch and valve on the M3 room with a fast emitter, the same two with
  losses x1.25 at 300 h, and the light room with a 4 min cycle. The one-minute grid is bit-identical over 480 h in all
  five. Calculation rows differ only by published rounding (at most 5e-4).
- The plant change applies at the same instant as the old drift hook, and gives the same b before and after it, bit
  for bit.
- An old valve run on the M3 room with a slow emitter is identical up to 84 h. At 84 h the old harness requested a
  calibration, and the runs diverge from there as expected.

## Tool mechanics

- Single-thread BLAS in every simulating command. Persistent workers free each run's objects: worker memory stays flat
  within 5 MB over 4 consecutive runs.
- Runs are stored under a key of their own inputs. A migrated lot is byte-identical through the store links. A fresh run
  with the same inputs gets the same key and is identical to the stored run.
- A dead worker is recorded as a failed run with its exit code; the lot goes on (tested by killing a worker).
