"""Command line: ``vtbench <command> <bench>``.

``<bench>`` is a bench folder (holding ``bench.yaml``) or the description file itself.
"""

from __future__ import annotations

import os

from .threads import THREAD_ENV

# Before numpy is imported by the modules below: a run simulated in this process (``vtbench run``) uses one thread,
# like the lot workers and the reference runs.
os.environ.update(THREAD_ENV)

import argparse  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from .arms import SnapshotError, check_bench_isolation, prepare_bench_trees  # noqa: E402
from .catalog import CatalogError  # noqa: E402
from .config import ConfigError, load_config  # noqa: E402
from .description import DescriptionError, load_description  # noqa: E402
from .freeze import check_freeze, read_freeze, write_freeze  # noqa: E402
from .metrics import MissingChannel  # noqa: E402
from .runner.store import STORE_DIR, RunStore, StoreError, lot_index_keys, migrate_lot  # noqa: E402

# Worker processes of a lot or a pilot, and the memory floor under which a lot stops (machine with 8 GB of RAM).
DEFAULT_JOBS = 3
DEFAULT_MIN_FREE_MB = 1500
DEFAULT_REFERENCE_JOBS = 2   # worker processes of the reference runs (short runs; leaves memory to the editor)
DEV_RUNS = "unfrozen"      # runs folder of the single runs made outside a frozen lot
PILOT_RUNS = "pilot"       # runs folder of the pilot (outside the frozen lot)
DEFAULT_REPORT_PORT = 8765  # port of ``report --serve``


def _print(message: str) -> None:
    print(message, flush=True)


def cmd_validate(args) -> int:
    """Description, options of every arm x cell, timed events, catalog names, metrics and rules; a lot also needs
    ``duration_h``, cells and seeds. Git refs are checked by ``snapshot``."""
    from .algorithms import get_adapter
    from .description.cells import run_spec
    from .evaluation import parse_evaluation

    description = load_description(args.bench)
    adapter = get_adapter(description.algorithm)
    missing = [k for k, v in (("duration_h", description.duration_h), ("cells", description.cells),
                              ("seeds", description.seeds)) if not v]
    if missing:
        raise DescriptionError(f"a lot needs {', '.join(missing)}: not given")
    try:
        adapter.options(description.algorithm_options, description.handler)
        for arm in description.arms:
            for cell in description.cells.values():
                spec = run_spec(description, arm, cell.name, description.seeds[0])   # catalog names, options merge
                adapter.options(spec.algorithm_options, spec.handler)
                adapter.check_run(spec)
                for _t, service, data in spec.events:
                    adapter.check_event(service, data)
    except ValueError as err:
        raise DescriptionError(f"{err}") from err
    spec = parse_evaluation(description)
    _check_identity_channels(spec.identity, adapter)
    _print(f"{description.name}: valid ({len(description.arms)} arms, reference {description.reference_arm}, "
           f"algorithm {description.algorithm}, handler {description.handler}; {len(description.run_keys())} runs "
           f"in the lot; {len(spec.metrics)} metrics, {len(spec.rules)} rules)")
    return 0


def adapter_calc_fields(adapter) -> tuple[str, ...]:
    """Calculation channels an adapter records (``CALC_FIELDS`` of its module): the names of the ``calc`` table."""
    import importlib

    fields = getattr(importlib.import_module(type(adapter).__module__), "CALC_FIELDS", None)
    if not fields:
        raise DescriptionError(f"algorithm '{adapter.name}': its adapter module declares no CALC_FIELDS")
    return tuple(fields)


def _check_identity_channels(identity: dict | None, adapter) -> None:
    """``validity.identical_until``: the event channel and the ignored channels are calculation channels of the
    adapter, by their bare names (``t``, not ``calc.t``)."""
    if identity is None:
        return
    fields = adapter_calc_fields(adapter)
    named = [("validity.identical_until.event.channel", identity["event"]["channel"])]
    named += [("validity.identical_until.ignore_channels", c) for c in identity.get("ignore_channels") or []]
    for where, channel in named:
        if str(channel) in fields:
            continue
        hint = ""
        if isinstance(channel, str) and "." in channel and channel.split(".", 1)[1] in fields:
            hint = f"; write the bare name '{channel.split('.', 1)[1]}'"
        raise DescriptionError(f"{where}: '{channel}' is not a calculation channel of the {adapter.name} adapter"
                               f"{hint} (known: {', '.join(fields)})")


def cmd_snapshot(args) -> int:
    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config, report=_print)
    failed = False
    for arm, result in check_bench_isolation(description, trees).items():
        if result["errors"]:
            failed = True
            _print(f"arm {arm}: import isolation FAILED")
            for error in result["errors"]:
                _print(f"  {error}")
        else:
            counts = ", ".join(f"{k} {v} modules" for k, v in result["checked"].items())
            _print(f"arm {arm}: import isolation ok ({counts})")
    return 1 if failed else 0


def cmd_freeze(args) -> int:
    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    if args.check:
        result = check_freeze(description, trees)
        if result.ok:
            _print(f"freeze ok ({result.current_id})")
            return 0
        _print(f"freeze MISMATCH (recorded {result.recorded_id}, current {result.current_id})")
        for line in result.differences:
            _print(f"  {line}")
        return 1
    path, fid = write_freeze(description, trees)
    _print(f"wrote {path} (freeze {fid})")
    return 0


def cmd_run(args) -> int:
    """One run in this process (development and identity checks; the lot runner comes later)."""
    from .algorithms import get_adapter
    from .description.cells import run_spec
    from .simulation.execute import execute_run, use_import_path

    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    spec = run_spec(description, args.arm, args.cell, args.seed, args.hours)
    if args.materialise_store_writes:
        import dataclasses

        spec = dataclasses.replace(spec, materialise_store_writes=True)
    out = args.out or (config.runs_dir / description.name / DEV_RUNS / spec.arm / spec.cell / f"seed_{spec.seed}")
    use_import_path(trees.sys_path_for(args.arm))
    record, _arrays = execute_run(spec, get_adapter(description.algorithm), out)
    _print(f"{spec.run_id}: {record['n_calc']} calculations, {record['wall_s']} s -> {out}")
    return 0


def _lot_dir(config, description, freeze_id: str) -> Path:
    return config.runs_dir / description.name / freeze_id


def cmd_pilot(args) -> int:
    """The pilot set of the description, outside the frozen lot (always run again)."""
    from .evaluation.spec import parse_evaluation
    from .report import pilot_report
    from .runner import RunKey, run_set

    description = load_description(args.bench)
    if description.pilot is None:
        raise DescriptionError("the description has no pilot section")
    parse_evaluation(description)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    p = description.pilot
    hours = p.duration_h or description.duration_h
    keys = [RunKey(a, c, s, hours) for a in p.arms for s in p.seeds for c in p.cells]
    out = config.runs_dir / description.name / PILOT_RUNS
    live = _live_report(pilot_report(description, out), resume=False)
    result = run_set(description, trees, config, keys, out, freeze_id=None, evaluation_id=None,
                     jobs=args.jobs, resume=False, report=_print, on_event=live,
                     min_free_mb=args.min_free_mb)
    _print(f"pilot: {len(result.done)} done, {len(result.failed)} failed in {result.wall_s} s -> {out}")
    _print_memory(result)
    return 1 if result.failed or result.stopped else 0


def cmd_lot(args) -> int:
    """Every arm x cell x seed of the frozen description; refuses on a freeze mismatch, checks again after."""
    import datetime as _dt

    from .evaluation.lot import write_json_atomic
    from .report import lot_report
    from .runner import RunKey, run_set

    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    check = check_freeze(description, trees)
    if not check.ok:
        _print(f"freeze MISMATCH (recorded {check.recorded_id}, current {check.current_id}): the lot does not start")
        for line in check.differences:
            _print(f"  {line}")
        return 1
    if description.duration_h is None:
        raise DescriptionError("duration_h is not given")
    fid = check.recorded_id
    out = _lot_dir(config, description, fid)
    keys = [RunKey(a, c, s, description.duration_h) for a, c, s in description.run_keys()]
    started = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    store = RunStore.for_lot(config.runs_dir / description.name, description, trees, description.run_keys(),
                             description.duration_h)
    try:
        in_store = store.prepare_lot(out, fid)
    except StoreError as err:
        _print(f"error: {err}")
        return 1
    _print(f"lot {description.name}, freeze {fid}: {len(keys)} runs -> {out} ({len(in_store)} already in the run "
           f"store {store.root})")
    live = _live_report(lot_report(description, out, read_freeze(description)))
    result = run_set(description, trees, config, keys, out, freeze_id=fid,
                     evaluation_id=check.recorded_evaluation_id, jobs=args.jobs, report=_print, on_event=live,
                     min_free_mb=args.min_free_mb, store=store)
    after = check_freeze(description, trees)
    write_json_atomic(out / "lot.json", {
        "bench": description.name, "freeze_id": fid, "evaluation_id": check.recorded_evaluation_id,
        "started": started, "finished": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "wall_s": result.wall_s, "jobs": args.jobs, "runs": len(keys), "done": result.done, "skipped": result.skipped,
        "failed": result.failed, "stopped": result.stopped, "interrupted": result.interrupted,
        "run_keys": {rid: run.key for rid, run in store.runs.items()},
        "memory": result.memory, "freeze_ok_after": after.ok, "freeze_differences_after": after.differences})
    _print(f"lot: {len(result.done)} done, {len(result.skipped)} skipped (already in the store), "
           f"{len(result.failed)} failed "
           f"in {result.wall_s} s; freeze after the lot: {'ok' if after.ok else 'MISMATCH'}")
    _print_memory(result)
    for line in after.differences:
        _print(f"  {line}")
    return 0 if after.ok and not result.failed and not result.stopped else 1


def _live_report(builder, *, resume: bool = True):
    """Install the report folder, show the runs already on disk (``resume``: a lot skips them) and return the
    runner's progress listener."""
    builder.install()
    if resume:
        builder.scan(force=False)
    builder.write_manifest()
    _print(f"report (live): {builder.out_dir / 'index.html'}")
    return builder.on_event


def _print_memory(result) -> None:
    peaks = list(result.memory.get("peak_rss_mb", {}).values())
    if peaks:
        _print(f"memory: worker peak {max(peaks)} MB, all workers together at most "
               f"{result.memory.get('max_workers_rss_mb')} MB, machine available at least "
               f"{result.memory.get('min_available_mb')} MB")
    if result.stopped:
        _print(f"STOPPED: {result.stopped}; interrupted runs: {result.interrupted}")


def cmd_report(args) -> int:
    """Rebuild the HTML report from the run folders (no simulation): the lot of the recorded freeze, the pilot, or
    the runs of ``--runs``. ``--serve``: serve that report folder over HTTP on this machine instead (no rebuild)."""
    from .report import ReportBuilder, build_report, lot_report, pilot_report, serve_report

    description = load_description(args.bench)
    config = load_config(args.config)
    freeze = read_freeze(description)
    if args.pilot:
        if description.pilot is None:
            raise DescriptionError("the description has no pilot section")
        builder = pilot_report(description, config.runs_dir / description.name / PILOT_RUNS, out_dir=args.out)
    elif args.runs is not None:
        builder = ReportBuilder(description, args.runs, args.out or args.runs / "report", source="runs",
                                keys=description.run_keys(), seeds=list(description.seeds),
                                cells=list(description.cells), duration_h=description.duration_h)
    elif freeze is not None:
        builder = lot_report(description, _lot_dir(config, description, freeze["freeze_id"]), freeze,
                             out_dir=args.out)
    else:
        raise DescriptionError("no freeze recorded: give --pilot or --runs DIR")
    if args.serve:
        return serve_report(builder.out_dir, port=args.port, report=_print)
    page = build_report(builder)
    counts = builder.manifest()["progress"]["counts"]
    _print(f"report of {builder.runs_dir}: {counts['done']} runs done, {counts['failed']} failed, "
           f"{counts['pending'] + counts['interrupted']} not done -> {page}")
    return 0


def cmd_eval(args) -> int:
    """Evaluate the lot of the recorded freeze (or the runs of ``--runs``) into results/eval.{json,md}."""
    from .algorithms import get_adapter
    from .evaluation import evaluate, load_lot, parse_evaluation, write_results

    description = load_description(args.bench)
    config = load_config(args.config)
    spec = parse_evaluation(description)
    freeze = read_freeze(description)
    checked = False
    if not args.no_freeze_check:
        trees = prepare_bench_trees(description, config)
        check = check_freeze(description, trees)
        if not check.ok:
            _print(f"freeze MISMATCH (recorded {check.recorded_id}, current {check.current_id}): no evaluation "
                   f"(refreeze after an evaluation change; --no-freeze-check for a draft)")
            for line in check.differences:
                _print(f"  {line}")
            return 1
        checked = True
    if args.runs is not None:
        lot_dir = args.runs
    elif freeze is not None:
        lot_dir = _lot_dir(config, description, freeze["freeze_id"])
    else:
        raise DescriptionError("no freeze recorded and no --runs folder given")
    evaluation_id = freeze.get("evaluation_id") if (freeze and checked) else None
    lot = load_lot(description, spec, lot_dir, evaluation_id=evaluation_id,
                   calc_states=get_adapter(description.algorithm).calc_states, recompute=args.recompute)
    result = evaluate(description, spec, lot, lot_dir, freeze, freeze_checked=checked)
    out = args.out or (description.folder / "results")
    json_path, md_path = write_results(result, out, spec)
    _print(f"{len(lot.runs)} runs ({lot.recomputed} metric sets computed), {len(lot.failed)} failed, "
           f"{len(lot.missing)} missing; validity {result['validity']['status']}, precondition "
           f"{result['precondition']['status']}")
    for variant, text in result["verdicts"].items():
        _print(f"  {variant}: {text}")
    _print(f"-> {json_path}, {md_path}")
    return 0


def cmd_reference(args) -> int:
    """Measure the reference values of the bench's cells by short simulations into ``<bench>/references.json``."""
    from .reference import ReferenceError, compute_references, read_references

    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    try:
        path = compute_references(description, trees, config, cells=args.cell, arm=args.arm, seeds=args.seeds,
                                  jobs=args.jobs, min_free_mb=args.min_free_mb, report=_print)
    except ReferenceError as err:
        _print(f"reference: {err}")
        return 1
    data = read_references(description.folder) or {}
    for cell, item in data.get("cells", {}).items():
        values = ", ".join(f"{k} {v:.4g}" if isinstance(v, (int, float)) else f"{k} {v}"
                           for k, v in item["values"].items())
        _print(f"  {cell} (study {item['study']}): {values}")
    _print(f"-> {path} (part of the evaluation freeze: refreeze the bench)")
    return 0


def cmd_clean(args) -> int:
    """Remove run data of the bench: the pilot, the lot folders of other freezes and the stored runs the current
    freeze does not use (``--all``: everything, the run store included)."""
    import shutil

    description = load_description(args.bench)
    config = load_config(args.config)
    root = config.runs_dir / description.name
    if not root.is_dir():
        _print(f"nothing to clean ({root} does not exist)")
        return 0
    freeze = read_freeze(description)
    if freeze is None and not args.all:
        _print(f"no freeze recorded for {description.name}: nothing is current, nothing removed "
               f"(--all removes every run of the bench)")
        return 1

    def remove(path: Path) -> None:
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink()) \
            if path.is_dir() and not path.is_symlink() else 0
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
        _print(f"removed {path} ({size / 1e6:.1f} MB)")

    keep = None if args.all else freeze["freeze_id"]
    for child in sorted(root.iterdir()):
        if child.name in (keep, STORE_DIR):
            continue
        remove(child)
    store_dir = root / STORE_DIR
    if store_dir.is_dir():
        if args.all:
            remove(store_dir)
        else:
            # the runs of the current freeze: its lot's index and the keys computed now (a lot not started yet)
            used = lot_index_keys(root / keep)
            trees = prepare_bench_trees(description, config)
            check = check_freeze(description, trees)
            if not check.ok:
                _print(f"run store kept whole: the freeze does not match the bench now (recorded {check.recorded_id},"
                       f" current {check.current_id}); refreeze, then clean again")
            else:
                if description.duration_h is not None and description.cells and description.seeds:
                    store = RunStore.for_lot(root, description, trees, description.run_keys(),
                                             description.duration_h)
                    used |= {run.key for run in store.runs.values()}
                for child in sorted(store_dir.iterdir()):
                    if child.name not in used:
                        remove(child)
                _print(f"kept {len(used)} stored runs of the current freeze")
    if keep:
        _print(f"kept the lot of the current freeze {keep}")
    return 0


def cmd_migrate(args) -> int:
    """Move the runs of the current freeze's lot from the old layout (run folders under the lot) into the run store,
    unchanged; report the lot folders of other freezes, which are left as they are."""
    description = load_description(args.bench)
    config = load_config(args.config)
    trees = prepare_bench_trees(description, config)
    check = check_freeze(description, trees)
    if not check.ok:
        _print(f"freeze MISMATCH (recorded {check.recorded_id}, current {check.current_id}): nothing migrated "
               f"(the run inputs of the lot must be the current ones; refreeze if only the tool changed)")
        for line in check.differences:
            _print(f"  {line}")
        return 1
    if description.duration_h is None:
        raise DescriptionError("duration_h is not given")
    root = config.runs_dir / description.name
    fid = check.recorded_id
    lot_dir = root / fid
    if lot_dir.is_dir():
        store = RunStore.for_lot(root, description, trees, description.run_keys(), description.duration_h)
        try:
            result = migrate_lot(store, lot_dir, fid)
        except StoreError as err:
            _print(f"error: {err}")
            return 1
        for item in result.moved:
            _print(f"moved {item['run']} -> {STORE_DIR}/{item['key']} ({item['files']} files, content digest "
                   f"{item['digest'][:16]} unchanged{'' if item['done'] else ', not done'})")
        _print(f"lot {fid}: {len(result.moved)} runs moved into {store.root}, {len(result.already)} already "
               f"linked, {len(result.absent)} never run")
    else:
        _print(f"no lot of the current freeze {fid}")
    others = sorted(c.name for c in root.iterdir() if c.is_dir() and c.name not in (fid, STORE_DIR, PILOT_RUNS,
                                                                                     DEV_RUNS)) \
        if root.is_dir() else []
    for name in others:
        _print(f"left as it is: lot {name} (another freeze: its run inputs cannot be checked against the bench now, "
               f"so its runs are not keyed; readable with --runs, removed by clean)")
    return 0


def cmd_diff_traces(args) -> int:
    from .trace_diff import diff_run

    result = diff_run(args.old, args.new, until_h=args.until_h)
    for line in result.lines:
        _print(line)
    _print("IDENTICAL" if result.identical else "DIFFERENT")
    return 0 if result.identical else 1


def cmd_diff_runs(args) -> int:
    from .trace_diff import diff_runs

    result = diff_runs(args.first, args.second, also_ignored=tuple(args.ignore or ()))
    for line in result.lines:
        _print(line)
    _print("IDENTICAL" if result.identical else "DIFFERENT")
    return 0 if result.identical else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vtbench", description=__doc__)
    parser.add_argument("--config", type=Path, default=None, help="machine configuration file")
    commands = parser.add_subparsers(dest="command", required=True)

    def bench_command(name: str, func, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("bench", type=Path)
        sub.set_defaults(func=func)
        return sub

    bench_command("validate", cmd_validate, "check the description file")
    bench_command("snapshot", cmd_snapshot, "build the arm and dependency snapshots, check import isolation")
    freeze = bench_command("freeze", cmd_freeze, "record the freeze, or check it with --check")
    freeze.add_argument("--check", action="store_true")
    run = bench_command("run", cmd_run, "run one arm x cell x seed in this process")
    run.add_argument("--arm", required=True)
    run.add_argument("--cell", required=True)
    run.add_argument("--seed", type=int, required=True)
    run.add_argument("--hours", type=float, default=None, help="duration (default: duration_h of the bench)")
    run.add_argument("--out", type=Path, default=None, help="output folder (default: the cache runs folder)")
    run.add_argument("--materialise-store-writes", action="store_true",
                     help="audit: materialise every store write even without a restart event")
    pilot = bench_command("pilot", cmd_pilot, "run the pilot set (outside the frozen lot)")
    lot = bench_command("lot", cmd_lot, "run the frozen lot (resumes: runs already done are skipped)")
    for sub in (pilot, lot):
        sub.add_argument("--jobs", type=int, default=DEFAULT_JOBS, help=f"worker processes (default {DEFAULT_JOBS})")
        sub.add_argument("--min-free-mb", type=float, default=DEFAULT_MIN_FREE_MB,
                         help=f"stop when the machine's available memory falls under this (default "
                              f"{DEFAULT_MIN_FREE_MB:g}; 0: no limit)")
    rep = bench_command("report", cmd_report, "rebuild the HTML report from the run data (no simulation)")
    rep.add_argument("--pilot", action="store_true", help="the pilot runs (report_pilot/ of the bench)")
    rep.add_argument("--runs", type=Path, default=None, help="another runs folder (report in <runs>/report)")
    rep.add_argument("--out", type=Path, default=None, help="report folder (default: report/ of the bench)")
    rep.add_argument("--serve", action="store_true",
                     help="serve the report folder on http://127.0.0.1:PORT/ until interrupted (no rebuild; the live "
                          "page follows a running lot)")
    rep.add_argument("--port", type=int, default=DEFAULT_REPORT_PORT,
                     help=f"port of --serve (default {DEFAULT_REPORT_PORT})")
    ev = bench_command("eval", cmd_eval, "evaluate the lot into results/eval.json and eval.md")
    ev.add_argument("--runs", type=Path, default=None, help="runs folder (default: the lot of the recorded freeze)")
    ev.add_argument("--out", type=Path, default=None, help="output folder (default: results/ of the bench)")
    ev.add_argument("--recompute", action="store_true", help="compute every metric again from the traces")
    ev.add_argument("--no-freeze-check", action="store_true", help="draft evaluation without the freeze check")
    ref = bench_command("reference", cmd_reference,
                        "measure the reference values of the cells (short simulations) into references.json")
    ref.add_argument("--cell", action="append", default=None, help="a cell (repeatable; default: every cell)")
    ref.add_argument("--arm", default=None, help="arm whose tree runs the references (default: the reference arm)")
    ref.add_argument("--seeds", type=int, nargs="+", default=None, help="seeds (default: the bench's seeds)")
    ref.add_argument("--jobs", type=int, default=DEFAULT_REFERENCE_JOBS,
                     help=f"worker processes (default {DEFAULT_REFERENCE_JOBS})")
    ref.add_argument("--min-free-mb", type=float, default=DEFAULT_MIN_FREE_MB,
                     help=f"refuse a batch of runs under this available memory (default {DEFAULT_MIN_FREE_MB:g})")
    clean = bench_command("clean", cmd_clean,
                          "remove the pilot, the lots of other freezes and the stored runs the current freeze does "
                          "not use")
    clean.add_argument("--all", action="store_true",
                       help="remove every run of the bench, the current lot and the run store too")
    bench_command("migrate", cmd_migrate,
                  "move the runs of the current freeze's lot (old layout) into the run store, unchanged")
    diff = commands.add_parser("diff-traces", help="compare an old-chain run with a run of this tool, bit for bit")
    diff.add_argument("old", type=Path, help="summary JSON of the old run (runs/<key>.json, traces/<key>.npz beside)")
    diff.add_argument("new", type=Path, help="folder of the new run (trace.npz, record.json)")
    diff.add_argument("--until-h", type=float, default=None, metavar="H",
                      help="compare the grid and the calculations up to this hour only (no summary values)")
    diff.set_defaults(func=cmd_diff_traces)
    diff_runs = commands.add_parser("diff-runs", help="compare two runs of this tool, bit for bit")
    diff_runs.add_argument("first", type=Path, help="folder of a run (trace.npz, record.json)")
    diff_runs.add_argument("second", type=Path, help="folder of the other run")
    diff_runs.add_argument("--ignore", action="append", metavar="PATH",
                           help="dotted record path left out of the comparison (repeatable), e.g. spec.arm")
    diff_runs.set_defaults(func=cmd_diff_runs)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (DescriptionError, ConfigError, SnapshotError, CatalogError, KeyError, MissingChannel, StoreError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
