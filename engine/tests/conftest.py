import subprocess
from pathlib import Path

import pytest

from engine_helpers import LANES, TICKET, git

MACHINE_HOME = Path.home()


FIXTURE_SCENARIO = "fixture.yaml"   # the project fixture's own hidden test, beside any a test writes


@pytest.fixture
def project(tmp_path) -> Path:
    """A project folder: lanes.yaml, one ticket, a hidden-tests manifest, a spec, and a bare origin with a main branch."""
    root = tmp_path / "project"
    (root / "tickets").mkdir(parents=True)
    (root / "holdouts").mkdir()
    (root / "spec").mkdir()   # the host's: the repository's own spec/ below is never handed to a worker
    (root / "spec" / "SPEC.md").write_text("# The thing, as the host keeps it\n")
    (root / "lanes.yaml").write_text(LANES)
    (root / "tickets" / "T-001.md").write_text(TICKET)
    (root / "holdouts" / "airlock.yaml").write_text(
        "project: thing\ncriteria: [AC-01, AC-02, AC-03]\nentry_points:\n  thing: bin/thing\n")
    (root / "holdouts" / "scenarios").mkdir()
    (root / "holdouts" / "scenarios" / FIXTURE_SCENARIO).write_text(
        "# hand-written: the fixture's one test, so that every criterion has hidden tests\nid: runs\ncriteria: [AC-01, AC-02, AC-03]\nsteps:\n  - run: thing\n    expect: {exit: 0}\n")
    seed = tmp_path / "seed"
    (seed / "spec").mkdir(parents=True)
    (seed / "spec" / "SPEC.md").write_text("# The thing\n")
    (seed / "build.sh").write_text("mkdir -p out/bin\n")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "seed@example.invalid")
    git(seed, "config", "user.name", "seed")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "skeleton")
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(root / "origin.git")], check=True)
    return root


@pytest.fixture(autouse=True)
def owner_files_in_a_temporary_folder(request, monkeypatch, tmp_path_factory):
    """Owner locks go to a temporary folder, except in tests that use real sandboxes: those must share the
    machine's own folder, or their sweep would take another live run's sandboxes for strays."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def the_network_is_up(request, monkeypatch):
    """No test opens a connection to see whether a host answers, except those that use real sandboxes: the network
    counts as up. A test about a dropped connection stands in its own answer."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        from airlock_engine import network
        monkeypatch.setattr(network, "reachable", lambda host, timeout=None: True)


@pytest.fixture(autouse=True)
def a_notification_is_tried_again_at_once(monkeypatch):
    """A notification the receiver did not take is tried once more a minute later, on a thread of its own. In tests it
    is tried again at once, in line, so what a run records is the same every time."""
    from airlock_engine import notify
    monkeypatch.setattr(notify, "RETRY_S", 0)
    monkeypatch.setattr(notify, "_thread", lambda work: work())


@pytest.fixture(autouse=True)
def a_stopped_worker_s_last_call_is_asked_after_at_once(request, monkeypatch):
    """The meter is asked for up to ten seconds what a cut-off worker's last call cost. A fake one is asked as often,
    with no wait between."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        from airlock_engine import metered
        monkeypatch.setattr(metered, "ASK_S", 0)


@pytest.fixture(autouse=True)
def stubs_are_taken_as_passed(request, monkeypatch):
    """A ticket lane is refused until stubs have passed on its hidden tests as they are now. Tests that write their own
    hidden tests are not about that: they run as if stubs had passed, except those marked `stubs_record`."""
    if not request.node.get_closest_marker("stubs_record"):
        from airlock_engine import proof
        monkeypatch.setattr(proof, "problem", lambda ledger_path, holdouts, lane: None)


@pytest.fixture(autouse=True)
def the_image_is_not_asked_about(request, monkeypatch):
    """No test asks Docker about the sandbox image, except those that use real sandboxes."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        from airlock_sandbox import image, layers
        monkeypatch.setattr(image, "stale", lambda name=None: None)
        # airlock's reader layer counts as built on whatever base, and is named without asking Docker.
        missing = layers.missing
        monkeypatch.setattr(layers, "reader_tag", lambda base=None: "airlock-reader:test")
        monkeypatch.setattr(layers, "missing", lambda name: None if name == "airlock-reader:test" else missing(name))


@pytest.fixture(autouse=True)
def the_owners_own_skills_are_not_looked_at(monkeypatch, tmp_path_factory):
    """`airlock check` notes an installed skill older than the one shipped: no test looks in the machine's own
    ~/.claude/skills. A test that sets HOME looks in its own."""
    from airlock_engine import skills
    empty = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(skills, "user_folder", lambda: (
        Path.home() if Path.home() != MACHINE_HOME else empty) / ".claude" / "skills")
