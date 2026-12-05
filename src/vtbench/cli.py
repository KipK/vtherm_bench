"""Command line: ``vtbench <command> <bench>``.

``<bench>`` is a bench folder (holding ``bench.yaml``) or the description file itself.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .arms import SnapshotError, check_bench_isolation, prepare_bench_trees
from .config import ConfigError, load_config
from .description import DescriptionError, load_description
from .freeze import check_freeze, write_freeze


def _print(message: str) -> None:
    print(message, flush=True)


def cmd_validate(args) -> int:
    description = load_description(args.bench)
    _print(f"{description.name}: valid ({len(description.arms)} arms, reference {description.reference_arm}, "
           f"algorithm {description.algorithm})")
    return 0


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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (DescriptionError, ConfigError, SnapshotError, KeyError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
