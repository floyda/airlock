import time

import pytest

from airlock_harness import generators
from airlock_harness.loader import HoldoutsError


def with_generator(project, write_exec, body):
    write_exec(project.holdouts / "generators" / "gen", body)
    project.manifest(generators=["generators/gen"])
    return project.load()


def test_output_is_bounded(project, write_exec, monkeypatch):
    monkeypatch.setattr(generators, "OUTPUT_LIMIT", 1000)
    hold = with_generator(project, write_exec, "#!/bin/sh\nwhile true; do echo '# filler'; done\n")
    with pytest.raises(HoldoutsError, match="generator generators/gen: output too large"):
        generators.generate(hold, 0)


def test_a_timeout_is_not_held_up_by_a_child_keeping_the_output_open(project, write_exec, monkeypatch):
    monkeypatch.setattr(generators, "TIMEOUT", 0.5)
    hold = with_generator(project, write_exec, "#!/bin/sh\nsleep 20 &\nsleep 20\n")
    started = time.monotonic()
    with pytest.raises(HoldoutsError, match="generator generators/gen: timed out"):
        generators.generate(hold, 0)
    assert time.monotonic() - started < 5
