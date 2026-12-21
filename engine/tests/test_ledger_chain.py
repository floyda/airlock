"""The ledger's hash chain: a row changed, removed or added by anything but airlock shows (airlock-lab design note
2026-12-21-airlock-tamper-evident-ledger-design.md)."""
import json
import sqlite3
import subprocess
import sys

import pytest

from airlock_engine import cli, control, forge, ledger as ledger_module, person, proof, report, view
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import FakeSandboxes, commits
from test_notify import notifying, received

MET = {"AC-01": "met", "AC-02": "met"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    box = FakeSandboxes(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    return box


@pytest.fixture
def airlock(project, capsys):
    def call(command, *args):
        code = cli.main([command, "--lanes", str(project / "lanes.yaml"), *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


def by_hand(path, *statements):
    """Change the ledger as another tool would: with SQLite, and not through airlock."""
    db = sqlite3.connect(path)
    for each in statements:
        db.execute(each)
    db.commit()
    db.close()


def two_runs(path):
    """T-001-1 with three events (links 1 to 4) and T-002-1 with two (links 5 to 7)."""
    ledger = Ledger(path)
    for ticket, count in (("T-001", 3), ("T-002", 2)):
        run = ledger.new_run(ticket, "toy", "h")
        for n in range(count):
            ledger.add(run, "a", {"n": n, "text": "naïve — ok"})
    ledger.close()
    return path


def before_the_chain(path):
    """The same ledger as an airlock older than the chain leaves it."""
    two_runs(path)
    by_hand(path, "DROP TABLE chain", "PRAGMA user_version=0")
    return path


def verified(path):
    ledger = Ledger(path, readonly=True)
    try:
        return ledger.verify()
    finally:
        ledger.close()


def passed_run(airlock, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(MET)
    assert airlock("run", "--lane", "toy", "--once", "--quiet")[0] == 0


# The chain itself.

def test_every_new_run_and_every_new_event_adds_one_link(tmp_path):
    ledger = Ledger(tmp_path / "ledger.db")
    assert ledger.verify() == ledger_module.Chain(0, None, None)
    run = ledger.new_run("T-001", "toy", "h")
    first = ledger.verify()
    ledger.add(run, "a", {})
    second = ledger.verify()
    assert (first.links, second.links) == (1, 2) and first.intact and second.intact and first.head != second.head
    assert ledger.link(run, 0) == first.head and ledger.link(run, 1) == second.head and ledger.link(run, 2) is None


def test_a_row_whose_link_cannot_be_written_is_not_written_either(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "ledger.db")
    run = ledger.new_run("T-001", "toy", "h")

    def fails(*args):
        raise sqlite3.OperationalError("disk is full")

    monkeypatch.setattr(ledger, "_add_link", fails)
    with pytest.raises(sqlite3.OperationalError):
        ledger.add(run, "a", {})
    with pytest.raises(sqlite3.OperationalError):
        ledger.new_run("T-002", "toy", "h")
    assert ledger.events(run) == [] and len(ledger.runs()) == 1 and ledger.verify().intact


@pytest.mark.parametrize("statement, said", [
    ("UPDATE events SET body = '{}' WHERE run_id = 'T-001-1' AND seq = 2", "event 2 of T-001-1 was changed"),
    ("UPDATE events SET at = 'x' WHERE run_id = 'T-002-1' AND seq = 1", "event 1 of T-002-1 was changed"),
    ("UPDATE runs SET lane = 'other' WHERE run_id = 'T-002-1'", "run T-002-1 was changed"),
    ("DELETE FROM events WHERE run_id = 'T-002-1' AND seq = 2", "event 2 of T-002-1 is missing"),
    ("DELETE FROM runs WHERE run_id = 'T-001-1'", "run T-001-1 is missing"),
    ("INSERT INTO runs VALUES ('T-005-1', 'T-005', 'toy', 'h', 'x')", "run T-005-1 is not in the chain"),
    ("INSERT INTO events VALUES ('T-001-1', 4, 'x', 'a', '{}')", "event 4 of T-001-1 is not in the chain"),
    ("DELETE FROM chain WHERE n = 3", "link 3 of the chain is missing"),
    ("DELETE FROM chain", "run T-001-1 is not in the chain"),
    ("DROP TABLE chain", "its chain was removed"),
])
def test_a_row_changed_removed_or_added_by_hand_breaks_the_chain_and_is_named(tmp_path, statement, said):
    path = two_runs(tmp_path / "ledger.db")
    assert verified(path).intact and verified(path).links == 7
    by_hand(path, statement)
    found = verified(path)
    assert found.problem == said and not found.intact


def test_an_event_removed_with_its_link_breaks_the_chain_at_the_link_that_is_gone(tmp_path):
    path = two_runs(tmp_path / "ledger.db")
    by_hand(path, "DELETE FROM events WHERE run_id = 'T-001-1' AND seq = 2", "DELETE FROM chain WHERE n = 3")
    assert verified(path).problem == "link 3 of the chain is missing"


def test_a_chain_taken_out_is_not_started_again_when_the_ledger_is_next_opened(tmp_path):
    path = two_runs(tmp_path / "ledger.db")
    by_hand(path, "DROP TABLE chain")
    Ledger(path).close()
    assert verified(path).problem == "its chain was removed"


def test_only_new_links_are_walked_when_an_earlier_answer_is_given(tmp_path):
    path = two_runs(tmp_path / "ledger.db")
    known = verified(path)
    ledger = Ledger(path)
    ledger.add("T-002-1", "b", {})
    again = ledger.verify(known)
    assert again == ledger.verify() and again.links == 8
    ledger.add("T-002-1", "b", {})
    by_hand(path, "UPDATE events SET kind = 'c' WHERE run_id = 'T-002-1' AND seq = 4")
    assert ledger.verify(again).problem == "event 4 of T-002-1 was changed"
    ledger.close()


WRITER = """
import sys
from pathlib import Path
from airlock_engine.ledger import Ledger
ledger = Ledger(Path(sys.argv[1]))
run = ledger.new_run("T-001", "toy", "h")
for n in range(100):
    ledger.add(run, "a", {"n": n})
"""


def test_two_processes_adding_at_once_still_give_one_unbroken_chain(tmp_path):
    path = before_the_chain(tmp_path / "ledger.db")   # so that both may also find it with no chain
    writers = [subprocess.Popen([sys.executable, "-c", WRITER, str(path)]) for _ in range(2)]
    assert [each.wait(60) for each in writers] == [0, 0]
    found = verified(path)
    assert found.intact and found.links == 1 + 2 * 101


# A ledger made before the chain.

def test_a_ledger_made_before_the_chain_gets_one_whose_first_link_covers_every_row_there_was(tmp_path):
    path = before_the_chain(tmp_path / "ledger.db")
    assert verified(path) == ledger_module.Chain(0, None, None, present=False)   # reading never writes
    ledger = Ledger(path)
    found = ledger.verify()
    assert found.intact and (found.links, found.older) == (1, 7) and found.since
    ledger.add("T-002-1", "b", {})                                              # an older run carried on
    ledger.new_run("T-003", "toy", "h")
    again = ledger.verify()
    assert again.intact and (again.links, again.since) == (3, found.since) and ledger.verify(found) == again
    ledger.close()


@pytest.mark.parametrize("statement", [
    "UPDATE events SET body = '{}' WHERE run_id = 'T-001-1' AND seq = 2",
    "DELETE FROM runs WHERE run_id = 'T-001-1'",
    "INSERT INTO runs VALUES ('T-005-1', 'T-005', 'toy', 'h', 'x')",
])
def test_an_older_row_changed_after_the_chain_was_started_breaks_it_at_its_first_link(tmp_path, statement):
    path = before_the_chain(tmp_path / "ledger.db")
    Ledger(path).close()
    by_hand(path, statement)
    problem = verified(path).problem
    assert problem.startswith("a row from before the chain was started (") and "changed, removed or added" in problem


def test_the_report_of_an_older_ledger_says_when_its_chain_starts(tmp_path):
    path = before_the_chain(tmp_path / "ledger.db")
    assert report.chain_text(verified(path)).startswith("ledger: no chain yet")
    Ledger(path).close()
    found = verified(path)
    said = report.chain_text(found, head=True)
    assert f"chain intact (1 link); chain starts at {found.since}" in said and "7 older rows" in said


# Where it is checked.

CHANGED = "UPDATE events SET body = '{}' WHERE run_id = 'T-001-1' AND seq = 2"


def test_check_refuses_a_broken_chain_and_run_starts_nothing_until_the_ledger_is_moved_aside(airlock, box, project):
    passed_run(airlock, box)
    assert airlock("check")[0] == 0
    home = project / ".airlock"
    by_hand(home / "ledger.db", CHANGED)
    code, _, err = airlock("check")
    assert code == 2 and "event 2 of T-001-1 was changed" in err and f"{home} is moved aside" in err
    count = len(box.opened)
    code, _, err = airlock("run", "--lane", "toy", "T-001")
    assert code == 2 and "the ledger's chain is broken" in err and len(box.opened) == count
    (project / "words.md").write_text("Again.\n")
    code, _, err = airlock("feedback", "T-001-1", str(project / "words.md"))
    assert code == 2 and "the ledger's chain is broken" in err and len(box.opened) == count
    home.rename(project / "airlock-broken")
    assert airlock("check")[0] == 0
    box.rounds.append(commits("other.py"))
    box.cards.append(MET)
    airlock("run", "--lane", "toy", "--once", "--quiet")
    assert len(box.opened) > count and verified(home / "ledger.db").intact


def test_a_stopped_run_is_not_resumed_on_a_broken_chain(airlock, box, project):
    path = project / ".airlock" / "ledger.db"
    ledger = Ledger(path)
    run = ledger.new_run("T-001", "toy", "h")
    ledger.add(run, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    ledger.add(run, "stage_started", {"stage": "intake", "iteration": 0})
    ledger.close()
    by_hand(path, CHANGED)
    code, _, err = airlock("resume", "T-001-1")
    assert code == 2 and "the ledger's chain is broken" in err and box.opened == []


def test_no_stubs_record_or_verdict_is_added_to_a_broken_ledger(airlock, box, project):
    from airlock_engine import lanes
    passed_run(airlock, box)
    path = project / ".airlock" / "ledger.db"
    by_hand(path, CHANGED)
    config = lanes.load(project / "lanes.yaml")
    with pytest.raises(control.CannotStart, match="chain is broken"):
        proof.start(config, "toy", services=cli.SERVICES)
    manifest = project / "holdouts" / "airlock.yaml"
    manifest.write_text(manifest.read_text() + "by_person: [AC-03]\n")
    with pytest.raises(person.Refused, match="chain is broken"):
        person.record(config, "toy", "AC-03", "met", "seen", commit="a" * 40)


def test_check_never_gives_an_older_ledger_its_chain(airlock, project):
    (project / ".airlock").mkdir()
    path = before_the_chain(project / ".airlock" / "ledger.db")
    assert airlock("check")[0] == 0 and not verified(path).present


def test_report_and_status_say_whether_the_chain_is_intact_and_report_gives_its_head(airlock, box, project):
    passed_run(airlock, box)
    path = project / ".airlock" / "ledger.db"
    found = verified(path)
    assert f"ledger: chain intact ({found.links} links); head {found.head}\n" in airlock("report", "T-001-1")[1]
    assert f"ledger: chain intact ({found.links} links)\n" in airlock("status")[1]
    by_hand(path, "UPDATE events SET at = '2026-01-01T00:00:00+00:00' WHERE seq = 2")
    for command, args in (("report", ("T-001-1",)), ("status", ())):
        code, out, _ = airlock(command, *args)
        assert code == 0 and out.startswith("ledger: chain BROKEN: event 2 of T-001-1 was changed\n")
        assert "intact" not in out


def test_an_export_holds_the_head_and_whether_the_chain_was_intact_and_never_the_break_s_words(airlock, box, project):
    passed_run(airlock, box)
    path = project / ".airlock" / "ledger.db"
    found = verified(path)
    assert airlock("export", "--out", str(project / "one.json"))[0] == 0
    made = json.loads((project / "one.json").read_text())["ledger"]
    assert made == {"intact": True, "links": found.links, "head": found.head}
    assert set(made) == view.EXPORT_FIELDS["ledger"]
    by_hand(path, "UPDATE events SET at = '2026-01-01T00:00:00+00:00' WHERE seq = 2")
    assert airlock("export", "--out", str(project / "two.json"))[0] == 0
    text = (project / "two.json").read_text()
    assert json.loads(text)["ledger"]["intact"] is False and "was changed" not in text


# Copies of the head kept elsewhere.

def test_every_notification_carries_the_hash_of_the_link_of_the_event_that_caused_it(airlock, box, project):
    file = notifying(project)
    passed_run(airlock, box)
    sent = received(file)
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    assert [each["kind"] for each in sent] == ["run_started", "attempt", "run_ended"]
    for each in sent:
        assert each["ledger_head"].startswith("sha256:")
        assert each["ledger_head"] == ledger.link(each["run_id"], each["seq"])
    ledger.close()


def test_check_head_finds_an_old_head_in_the_chain_and_says_when_it_is_not_there(airlock, box, project):
    file = notifying(project)
    passed_run(airlock, box)
    first = received(file)[0]
    links = verified(project / ".airlock" / "ledger.db").links
    for given in (first["ledger_head"], first["ledger_head"].removeprefix("sha256:").upper()):
        code, out, _ = airlock("check", "--head", given)
        assert code == 0 and f"the hash is link 2 of {links} in the ledger's chain: event 1 of T-001-1" in out
    code, out, err = airlock("check", "--head", "sha256:" + "0" * 64)
    assert code == 2 and "the hash is not in the ledger's chain" in err and "nothing wrong" not in out
    code, _, err = airlock("check", "--head", "abc")
    assert code == 2 and "whole hash" in err


def test_a_ledger_cut_short_or_made_again_whole_is_shown_only_by_a_head_kept_elsewhere(airlock, project):
    (project / ".airlock").mkdir()
    path = two_runs(project / ".airlock" / "ledger.db")
    head = verified(path).head
    by_hand(path, "DELETE FROM events WHERE run_id = 'T-002-1' AND seq = 2", "DELETE FROM chain WHERE n = 7")
    assert verified(path).intact   # what a chain alone cannot show
    code, _, err = airlock("check", "--head", head)
    assert code == 2 and "the hash is not in the ledger's chain" in err


def test_a_head_past_a_break_is_not_vouched_for(airlock, project):
    (project / ".airlock").mkdir()
    path = two_runs(project / ".airlock" / "ledger.db")
    head = verified(path).head
    by_hand(path, CHANGED)
    code, out, err = airlock("check", "--head", head)
    assert code == 2 and "is link 7 of the ledger's chain, but the chain is broken before it" in err
