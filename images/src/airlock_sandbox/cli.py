"""Command line for the sandbox launcher. See docs/interfaces.md."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import launcher, paths
from .openshell import SandboxError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="airlock-sandbox")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build-image", help="build the sandbox image")

    validate = commands.add_parser("validate", help="build, then run the hidden tests, in sandboxes")
    validate.add_argument("--source", type=Path, required=True)
    validate.add_argument("--build-cmd", required=True)
    validate.add_argument("--built-dir", required=True)
    validate.add_argument("--holdouts", type=Path, required=True)
    validate.add_argument("--out", type=Path, required=True)
    validate.add_argument("--label", default="unlabelled")
    validate.add_argument("--seed", type=int, default=0)
    validate.add_argument("--mutants", action="store_true")

    worker = commands.add_parser("worker", help="run a command in a worker sandbox")
    worker.add_argument("--repo", type=Path, required=True)
    worker.add_argument("--spec", type=Path, required=True)
    worker.add_argument("--out", type=Path, required=True)
    worker.add_argument("--token-file", type=Path, default=paths.TOKEN_FILE)
    worker.add_argument("cmd", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build-image":
            print(launcher.build_image())
            return 0
        if args.command == "validate":
            return launcher.validate(
                source=args.source, build_cmd=args.build_cmd, built_dir=args.built_dir,
                holdouts=args.holdouts, out=args.out, label=args.label, seed=args.seed, mutants=args.mutants,
            )
        command = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
        if not command:
            parser.error("worker needs a command after --")
        return launcher.worker(
            repo=args.repo, spec=args.spec, command=command, out=args.out, token_file=args.token_file,
        ).exit_code
    except launcher.BuildFailed as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 3
    except SandboxError as exc:
        print(f"sandbox error: {exc}", file=sys.stderr)
        return 2
