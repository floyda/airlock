"""A person's verdict on a criterion only a person can judge is kept in the ledger, and reports say where each such
criterion stands (airlock-lab design note 2026-12-18-airlock-person-verdicts-design.md)."""
import pytest
from airlock_engine import cli, crossing, lanes, person, report
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from test_carried_gate import _event, manifest, tested

TIP = "ed317f1" + "0" * 33
OLDER = "8230df1" + "0" * 33


class Tip:
    """A forge that says where the base branch is."""

    def __init__(self, tip=TIP):
        self.tip = tip

    def branch_tip(self, name, branch):
        return self.tip


def by_person(project):
    manifest(project, "by_person: [AC-04, AC-05]\n")
    tested(project, "AC-01", "AC-02", "AC-03")
    return lanes.load(project / "lanes.yaml")


def kept(project, run_id):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return [each.body for each in ledger.events(run_id) if each.kind == person.EVENT]
    finally:
        ledger.close()


def lines(project, config, tip=TIP):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return person.lines(config, ledger, "toy", lambda repo: Tip(tip))
    finally:
        ledger.close()


def test_a_verdict_on_a_by_person_criterion_is_recorded_with_its_commit_identity_time_and_line(project):
    config = by_person(project)
    run_id = person.record(config, "toy", "AC-04", "met", "seems to  play\nalright", forges=lambda repo: Tip(),
                           identity=lambda: "Andy")
    assert run_id == "verdict-1"
    (body,) = kept(project, run_id)
    assert body == {"criterion": "AC-04", "verdict": "met", "line": "seems to play alright", "commit": TIP, "by": "Andy"}
    ledger = Ledger(project / ".airlock" / "ledger.db")
    assert ledger.events(run_id)[1].at   # the time is the event's own
    ledger.close()


def test_a_verdict_on_a_criterion_that_is_not_by_person_is_refused(project):
    config = by_person(project)
    with pytest.raises(person.Refused, match="not listed under by_person"):
        person.record(config, "toy", "AC-01", "met", "fine", forges=lambda repo: Tip())
    with pytest.raises(person.Refused):
        person.record(config, "toy", "AC-04", "maybe", "fine", forges=lambda repo: Tip())
    with pytest.raises(person.Refused, match="300"):
        person.record(config, "toy", "AC-04", "met", "x" * 301, forges=lambda repo: Tip())


def test_a_verdict_may_name_the_commit_it_was_judged_on(project):
    config = by_person(project)
    run_id = person.record(config, "toy", "AC-05", "not_met", "not much fun", commit=OLDER)
    assert kept(project, run_id)[0]["commit"] == OLDER


def test_a_passed_run_s_report_gives_each_by_person_criterion_s_latest_verdict_or_says_it_was_never_judged(project):
    config = by_person(project)
    person.record(config, "toy", "AC-04", "not_met", "not much fun", forges=lambda repo: Tip(), identity=lambda: "Andy")
    person.record(config, "toy", "AC-04", "met", "seems to play alright", forges=lambda repo: Tip(),
                  identity=lambda: "Andy")
    said = lines(project, config)
    assert said[0].startswith("AC-04: met (Andy, ") and said[0].endswith(', on ed317f1): "seems to play alright"')
    assert said[1] == "AC-05: never judged"
    events = [_event("graph_result", {"result": "passed", "reason": "", "by_person": ["AC-04", "AC-05"]})]
    gate = report.gate_lines(summarise(events), said)
    assert gate[1] == "For a person to judge: AC-05: never judged."


def test_a_verdict_on_a_commit_the_base_branch_has_moved_past_is_reported_as_needing_a_new_judgement(project):
    config = by_person(project)
    person.record(config, "toy", "AC-04", "met", "seems to play alright", commit=OLDER)
    assert lines(project, config)[0] == "AC-04: met on 8230df1; main has moved since; judge it again"


def test_a_not_met_verdict_is_reported_and_stops_no_run(project):
    from airlock_engine import checks
    config = by_person(project)
    before = checks.problems(project / "lanes.yaml")
    person.record(config, "toy", "AC-05", "not_met", "not much fun", forges=lambda repo: Tip(), identity=lambda: "Andy")
    assert lines(project, config)[1].startswith("AC-05: NOT MET (Andy, ")
    assert checks.problems(project / "lanes.yaml") == before   # nothing refuses a run for it


def test_no_worker_prompt_holds_a_person_s_verdict(project):
    config = by_person(project)
    person.record(config, "toy", "AC-04", "met", "seems to play alright", forges=lambda repo: Tip())
    for made in (crossing.first_prompt("the ticket", "sh build.sh"),
                 crossing.repair_prompt("the ticket", "sh build.sh", None),
                 crossing.sabotage_prompt("AC-01", "sh build.sh")):
        assert "play alright" not in made and person.EVENT not in made


def test_list_gives_each_by_person_criterion_s_latest_verdict(project):
    config = by_person(project)
    person.record(config, "toy", "AC-04", "met", "seems to play alright", forges=lambda repo: Tip(), identity=lambda: "Andy")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.list_text(config, ledger, lambda repo: Tip())
    finally:
        ledger.close()
    assert "  person  AC-04: met (Andy, " in text and "  person  AC-05: never judged" in text


def test_the_judged_command_records_a_verdict_and_refuses_one_that_is_not_by_person(project, capsys, monkeypatch):
    by_person(project)
    monkeypatch.setattr(cli, "SERVICES", None)
    monkeypatch.chdir(project)
    assert cli.main(["judged", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "AC-04", "met",
                     "plays well", "--commit", TIP]) == 0
    assert "recorded AC-04: met (verdict-1)" in capsys.readouterr().out
    assert cli.main(["judged", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "AC-01", "met",
                     "plays well", "--commit", TIP]) != 0
