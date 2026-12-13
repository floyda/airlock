"""On a machine whose git is too old for airlock, the tests that need git are skipped with the reason, rather
than failing one by one. The engine runs git in almost every test, so all of it is skipped; elsewhere a test
that needs git is marked `git`. `airlock check` refuses such a machine in the same words."""
from pathlib import Path

import pytest

from airlock_sandbox import gitcheck

ENGINE = Path(__file__).parent / "engine"


def pytest_collection_modifyitems(config, items):
    why = gitcheck.problem()
    if why is None:
        return
    skip = pytest.mark.skip(reason=why)
    for item in items:
        if item.path.is_relative_to(ENGINE) or item.get_closest_marker("git"):
            item.add_marker(skip)
