#!/usr/bin/env python3
"""Runs one ticket through real sandboxes with the test-only route to the dummy model. A test that must kill
the engine runs this as a process, since the `airlock` command has, rightly, no way to add that route."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from airlock_engine import control  # noqa: E402
from test_meter_sandbox import dummied  # noqa: E402

if __name__ == "__main__":
    print(control.start(Path(sys.argv[1]), "toy", services=dummied()), flush=True)
