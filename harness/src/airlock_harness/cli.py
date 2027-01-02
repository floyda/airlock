"""Command line for the harness. See docs/interfaces.md for the exit statuses."""
from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path

from . import __version__, generators, loader, mutants, scorecard, sealed, stubs, trace


def _count(text: str) -> int:
    if (value := int(text)) < 1:
        raise ValueError(text)
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="airlock-harness")
    parser.add_argument("--version", action="version", version=f"airlock-harness {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="check a hidden-tests folder")
    validate.add_argument("holdouts", type=Path)

    run = commands.add_parser("run", help="run the hidden tests against a built folder")
    run.add_argument("--holdouts", type=Path, required=True)
    run.add_argument("--build", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--build-label", default="")
    run.add_argument("--seed", type=int, default=0)
    run.add_argument("--seal", action="store_true", help="refuse to run if the program under test cannot be sealed")

    check = commands.add_parser("mutants", help="check that every broken build is caught")
    check.add_argument("--holdouts", type=Path, required=True)
    check.add_argument("--good", type=Path, required=True)
    check.add_argument("--seed", type=int, default=0)
    check.add_argument("--seal", action="store_true", help="refuse to run if the builds cannot be sealed")

    proof = commands.add_parser("stubs", help="check that every scenario fails on trivial stub programs")
    proof.add_argument("--holdouts", type=Path, required=True)
    proof.add_argument("--seed", type=int, default=0)
    proof.add_argument("--seal", action="store_true", help="refuse to run if the stubs cannot be sealed")

    played = commands.add_parser("trace", help="play hidden tests on a build and say which functions each one runs")
    played.add_argument("--holdouts", type=Path, required=True)
    played.add_argument("--build", type=Path, required=True)
    played.add_argument("--wanted", type=Path, required=True, help="the tests to play and the functions asked about, as JSON")
    played.add_argument("--tracer", type=Path, help="a program to trace with, in place of airlock's own")
    played.add_argument("--out", type=Path, required=True)
    played.add_argument("--seal", action="store_true", help="refuse to run if the program under test cannot be sealed")
    for each in (run, check, proof, played):
        each.add_argument("--at-once", type=_count, metavar="N",
                          help="run at most N scenarios side by side; 1: one by one")
    return parser


def main(argv: list[str] | None = None) -> int:
    # An ignored SIGCHLD, inherited from whoever started us, makes the kernel reap every child at once: the broker
    # could then never tell the step's program was alive, and every step would be an error. Before any child.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    args = _parser().parse_args(argv)
    try:
        holdouts = loader.load(args.holdouts)
        if args.command == "validate":
            generated = generators.generate(holdouts, 0, twice=True)
            if missing := loader.untested(holdouts.manifest, [*holdouts.scenarios, *generated]):
                for each in missing:
                    print(f"{each} has no hidden tests; write some, or list it under by_person or retired",
                          file=sys.stderr)
                return 2
            print(f"ok: {len(holdouts.scenarios)} scenarios, {len(generated)} generated (seed 0), "
                  f"{len(holdouts.manifest.criteria)} criteria")
            return 0
        if args.command == "run":
            card = scorecard.run_suite(holdouts, args.build, build_label=args.build_label, seed=args.seed,
                                       seal=True if args.seal else None, at_once=args.at_once)
            args.out.write_text(card.model_dump_json(indent=2) + "\n", encoding="utf-8")
            judged = set(holdouts.manifest.judged())
            statuses = {status for criterion, status in card.criteria.items() if criterion in judged}
            return 2 if "error" in statuses else 0 if statuses == {"met"} else 1
        if args.command == "trace":
            made = trace.play(holdouts, args.build, json.loads(args.wanted.read_text(encoding="utf-8")), own=args.tracer,
                              seal=True if args.seal else None, at_once=args.at_once)
            args.out.write_text(json.dumps(made) + "\n", encoding="utf-8")
            return 0
        if args.command == "stubs":
            report = stubs.check(holdouts, args.seed, seal=True if args.seal else None, at_once=args.at_once)
            print(json.dumps(report, indent=2))
            return 2 if report["error"] else 0 if report["ok"] else 1
        report = mutants.check(holdouts, args.good, args.seed, seal=True if args.seal else None, at_once=args.at_once)
        print(json.dumps(report, indent=2))
        return 2 if report["error"] else 0 if report["ok"] else 1
    except loader.HoldoutsError as exc:
        print(exc, file=sys.stderr)
        return 2
    except sealed.Unsealable as exc:
        # In a fixed form, so the launcher can tell a harness that would not run unsealed from any other fault.
        print(f"airlock-harness: seal_unavailable: {' '.join((exc.strerror or str(exc)).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        # A fault in the harness itself: one line, and status 2 so it is never read as "not met".
        print(f"airlock-harness: {type(exc).__name__}: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
