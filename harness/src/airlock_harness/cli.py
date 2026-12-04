"""Command line for the harness."""
import argparse

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="airlock-harness")
    parser.add_argument("--version", action="version", version=f"airlock-harness {__version__}")
    parser.parse_args(argv)
    return 0
