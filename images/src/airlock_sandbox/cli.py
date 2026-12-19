"""Command line for the sandbox launcher. See docs/interfaces.md."""
from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from . import image, launcher, layers, paths
from .openshell import SandboxError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="airlock-sandbox")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build-image", help="build the sandbox image, then airlock's reader layer on it")
    build.add_argument("--name", default=None, help="the image to build (default: the configured base image)")
    build.add_argument("--build-arg", dest="build_args", action="append", default=[], metavar="KEY=VALUE",
                       help="passed to docker build as it is; may be given more than once")
    check = commands.add_parser("check-image", help="check that an image holds this checkout's harness")
    check.add_argument("name")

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
    worker.add_argument("--token-file", type=Path, default=None,
                        help="defaults to ~/.config/airlock/claude-token, which may be absent")
    worker.add_argument("cmd", nargs=argparse.REMAINDER)
    return parser


def _terminate(signum: int, frame: object) -> None:
    """Turn SIGTERM into an exit, so that the sandboxes' finally blocks delete them."""
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    previous = signal.signal(signal.SIGTERM, _terminate)
    try:
        return _run(argv)
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run(argv: list[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build-image":
            base = launcher.build_image(args.name, args.build_args)
            print(base, flush=True)
            print(launcher.build_reader(base))
            return 0
        if args.command == "check-image":
            if why := image.check(args.name):
                print(why, file=sys.stderr)
                return 1
            print(f"{args.name}: holds this checkout's harness")
            return 0
        if args.command == "validate":
            return launcher.validate(
                source=args.source, build_cmd=args.build_cmd, built_dir=args.built_dir,
                holdouts=args.holdouts, out=args.out, label=args.label, seed=args.seed, mutants=args.mutants,
            )
        command = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
        if not command:
            parser.error("worker needs a command after --")
        if args.token_file is not None and not args.token_file.is_file():
            print(f"token file not found: {args.token_file}", file=sys.stderr)
            return 2
        result = launcher.worker(
            repo=args.repo, spec=args.spec, command=command, out=args.out,
            token_file=args.token_file if args.token_file is not None else paths.TOKEN_FILE,
        )
        if result.withheld is not None:
            print(f"repo not delivered: {result.withheld}", file=sys.stderr)
        return result.exit_code
    except layers.LayerError as exc:
        print(f"reader layer not built: {_one_line(exc)}", file=sys.stderr)
        return 3
    except launcher.BuildFailed as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 3
    except SandboxError as exc:
        print(f"sandbox error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"usage error: {_one_line(exc)}", file=sys.stderr)
        return 2
    except Exception as exc:  # a bug or an unexpected system error: still a clean one-line failure
        print(f"unexpected error: {type(exc).__name__}: {_one_line(exc)}", file=sys.stderr)
        return 2


def _one_line(exc: BaseException) -> str:
    """All of an error's words, its lines joined into one: OpenShell's errors say what went wrong after the first."""
    return " ".join(line.strip() for line in str(exc).splitlines() if line.strip()) or type(exc).__name__
