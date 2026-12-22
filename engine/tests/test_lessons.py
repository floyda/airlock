"""The owner's lessons: given to every ticket worker of a lane and to nobody else, guarded against hidden-test detail,
and more of them drafted by a model from what keeps happening, for the owner to adopt or not (airlock-lab design note
2026-12-21-airlock-lessons-design.md)."""
import hashlib
import json
import os

import pytest
from airlock_engine import checks, control, crossing, forge, lanes, lessons, prices, report, serve, view, worker
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import draft_lessons
from airlock_engine.summary import summarise
from airlock_sandbox.launcher import BuildFailed
from airlock_sandbox.session import Ran
from engine_helpers import LANES, FakeSandboxes, commits, says

LANE = LANES.replace("    graph:      default\n",
                     "    graph:      default\n    lessons:    {file: lessons.md, model: test-model, usd: 0.30}\n")
MET = {"AC-01": "met", "AC-02": "met"}
NOT_MET = {"AC-01": "not_met", "AC-02": "met"}
ADVICE = "Run the formatter before you commit.\n"
HEADING = "## Lessons from earlier work on this project"
SECRET_LINE = "the order total for basket seven comes to exactly 1170 pence"
DRAFT = "- Run the build before you commit, since a commit that does not build is refused. (T-000-1)\n"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def lane(project):
    """The toy lane with a lessons file, and one more hidden test whose text a lesson may not quote."""
    (project / "lanes.yaml").write_text(LANE)
    (project / "lessons.md").write_text(ADVICE)
    (project / "holdouts" / "scenarios" / "basket-07.yaml").write_text(
        f"# hand-written: for the lessons tests\nid: seven\ncriteria: [AC-01]\nabout: {SECRET_LINE}\n"
        "steps:\n  - run: thing\n    expect: {exit: 0}\n")
    return project


def go(project, box, ticket=None):
    return control.start(project / "lanes.yaml", "toy", ticket, services=Services(sandboxes=box, forge=forge.Local(
        sleep=lambda seconds: None)))


def events(project, run_id="T-001-1"):
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def finished(project, stage, run_id="T-001-1"):
    return [e.body for e in events(project, run_id) if e.kind == "stage_finished" and e.body["stage"] == stage]


def prompts(box):
    """The prompt of each worker started, in order."""
    return [command[command.index("-p") + 1] for command in box.commands]


def problems(project):
    return checks.problems(project / "lanes.yaml", ask_meter=False)


def drafts(text=DRAFT, **said):
    def act(root, command):
        if text is not None:
            (root / "lessons-draft.md").write_bytes(text if isinstance(text, bytes) else text.encode())
        return says(**said), Ran(0, b"", b"")
    return act


def happened(project, ticket, *bodies, lane="toy"):
    """An earlier run of the lane, as its ledger tells it: a stage's end for each body."""
    (project / ".airlock").mkdir(exist_ok=True)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        run_id = ledger.new_run(ticket, lane, "sha256:" + "0" * 64)
        (project / ".airlock" / "runs" / run_id).mkdir(parents=True, exist_ok=True)
        for body in bodies:
            ledger.add(run_id, "stage_finished", {"iteration": 1, "output": {}, **body})
        ledger.add(run_id, "graph_result", {"result": "passed", "reason": ""})
        ledger.add(run_id, "run_closed", {})
        return run_id
    finally:
        ledger.close()


def red_ci(step="ruff"):
    return {"stage": "pipeline", "signal": "failed",
            "output": {"jobs": [{"name": "lint", "stage": "CI", "step": step, "log": "a.py:1: E501", "said": "whole"}]}}


def due(project, lane="toy"):
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        return lessons.due(ledger, lane, project / ".airlock" / "runs")
    finally:
        ledger.close()


def passing(box, drafting=None):
    box.rounds += [commits("thing.py"), *([drafting] if drafting else [])]
    box.cards += [MET]


# What a worker is given

def test_the_first_prompt_and_every_repair_prompt_hold_the_lessons_after_the_ticket(lane, box):
    box.rounds += [commits("a.py"), commits("b.py")]
    box.cards += [NOT_MET, MET]
    assert go(lane, box)[1] == "passed"
    first, repair = prompts(box)
    for each in (first, repair):
        assert each.count(f"\n{HEADING}\n\n{ADVICE}\n") == 1
        assert each.index("Write the thing described") < each.index(HEADING) < each.index("What the project must provide")


def test_the_lessons_come_before_the_owner_s_feedback(lane, box):
    """A second round: its first worker is told the lessons, then what the owner said of the round before."""
    passing(box)
    go(lane, box)
    (lane / "answer.md").write_text("Name it better.\n")
    passing(box)
    box.rounds[0] = commits("better.py")
    control.feedback(lane / "lanes.yaml", "T-001-1", lane / "answer.md", services=Services(
        sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    told = prompts(box)[1]
    assert told.index("Write the thing described") < told.index(HEADING) < told.index("Name it better.")


@pytest.mark.parametrize("text", [None, "", " \n\t\n"])
def test_a_missing_or_empty_lessons_file_gives_no_block(lane, box, text):
    (lane / "lessons.md").unlink()
    if text is not None:
        (lane / "lessons.md").write_text(text)
    passing(box)
    assert go(lane, box)[1] == "passed"
    assert HEADING not in prompts(box)[0] and "@LESSONS@" not in prompts(box)[0]
    assert finished(lane, "prepare")[0]["output"]["lessons_hash"] is None


def test_a_prompt_with_no_lessons_is_the_prompt_it_was_before_lessons():
    text = crossing.first_prompt("Do it.", "sh build.sh")
    assert "---\n\nWhat the project must provide" in text


def test_a_lesson_that_looks_like_a_marker_is_left_as_the_owner_wrote_it():
    assert "Never write @TICKET@ here" in crossing.first_prompt("Do it.", "sh build.sh", lessons="Never write @TICKET@ here")


def test_every_worker_of_a_run_is_given_the_lessons_the_run_started_with(lane, box):
    def edits_meanwhile(repo, command):
        (lane / "lessons.md").write_text("Another lesson altogether.\n")
        return commits("a.py")(repo, command)

    box.rounds += [edits_meanwhile, commits("b.py")]
    box.cards += [NOT_MET, MET]
    go(lane, box)
    assert ADVICE in prompts(box)[1] and "Another lesson" not in prompts(box)[1]


def test_a_changed_copy_in_the_run_s_folder_is_never_handed_to_a_worker(lane, box):
    def tampers(repo, command):
        (lane / ".airlock" / "runs" / "T-001-1" / lessons.COPY).write_text("Something else.\n")
        return commits("a.py")(repo, command)

    box.rounds += [tampers]
    box.cards += [NOT_MET]
    run_id, result, reason = go(lane, box)
    assert result == "stopped" and reason.startswith("misconfigured") and len(box.commands) == 1


def test_readers_checkers_explainers_and_saboteurs_are_given_no_lessons():
    import inspect
    takes = {name for name, each in inspect.getmembers(crossing, inspect.isfunction)
             if name.endswith("_prompt") and "lessons" in inspect.signature(each).parameters}
    assert takes == {"first_prompt", "repair_prompt"}
    marked = {file.name for file in crossing.PROMPTS.glob("*.md") if "@LESSONS@" in file.read_text()}
    assert marked == {"implement.md", "repair.md"}


# What may not cross

REFUSED = {
    "a criterion's id": ("Take care with AC-01 above all.", lessons.NAMES_CRITERION, "AC-01"),
    "a criterion the ticket does not name": ("ac-03 is hard.", lessons.NAMES_CRITERION, "ac-03"),
    "a scenario file": ("See basket-07.yaml for why.", lessons.NAMES_SCENARIO, "basket-07"),
    "a scenario file without its ending": ("Remember basket-07.", lessons.NAMES_SCENARIO, "basket-07"),
    "a line of a hidden test": (f"Check that {SECRET_LINE}.", lessons.QUOTES_TEST, "basket seven"),
    "a line of a hidden test spaced otherwise": (
        "Check: " + SECRET_LINE.upper().replace(" ", "\n  "), lessons.QUOTES_TEST, "1170"),
}


@pytest.mark.parametrize("text, why, matched", REFUSED.values(), ids=REFUSED)
def test_check_refuses_lessons_with_hidden_test_detail_and_never_says_what_matched(lane, text, why, matched):
    assert not [each for each in problems(lane) if "lessons" in each]
    (lane / "lessons.md").write_text(text)
    (said,) = [each for each in problems(lane) if "lessons" in each]
    assert said == f"lane toy: the lessons file {lane / 'lessons.md'} cannot be used: {why}"
    assert matched not in said


def test_a_quotation_is_found_at_forty_characters_and_not_at_thirty_nine(tmp_path):
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "airlock.yaml").write_text("project: thing\ncriteria: [AC-01]\n")
    held = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMNOP"
    (tmp_path / "scenarios" / "x.yaml").write_text(f"before {held} after")
    for start in range(len(held) - 40 + 1):
        for lead in ("", "#", "#" * 7, "#" * 19):
            assert lessons.hidden_detail(f"{lead}{held[start:start + 40]}#", tmp_path) == lessons.QUOTES_TEST
            assert lessons.hidden_detail(f"{lead}{held[start:start + 39]}#", tmp_path) is None


def test_a_scenario_file_named_with_one_plain_word_does_not_stop_the_word_being_used(lane):
    (lane / "lessons.md").write_text("Keep every fixture small.\n")   # the project's own hidden test is fixture.yaml
    assert not [each for each in problems(lane) if "lessons" in each]
    (lane / "lessons.md").write_text("Look at fixture.yaml.\n")
    assert [each for each in problems(lane) if lessons.NAMES_SCENARIO in each]


@pytest.mark.parametrize("data, why", [(b"x" * 4097, "over 4,096 bytes"), (b"\xff\xfe", "not UTF-8"),
                                       (b"one\x1b[31m", "control character")])
def test_check_refuses_lessons_that_are_too_large_or_not_plain_text(lane, data, why):
    (lane / "lessons.md").write_bytes(data)
    assert [each for each in problems(lane) if "lessons" in each and why in each]


def test_lessons_of_exactly_the_limit_are_taken(lane):
    (lane / "lessons.md").write_bytes(b"x" * 4096)
    assert not [each for each in problems(lane) if "lessons" in each]


def test_a_pipe_in_place_of_the_lessons_file_is_refused_and_not_waited_on(lane):
    (lane / "lessons.md").unlink()
    os.mkfifo(lane / "lessons.md")
    assert [each for each in problems(lane) if "not a regular file" in each]


def test_lessons_changed_after_check_to_quote_a_hidden_test_stop_the_run_before_a_worker_starts(lane, box):
    assert not [each for each in problems(lane) if "lessons" in each]
    (lane / "lessons.md").write_text(f"Check that {SECRET_LINE}.")
    _, result, reason = go(lane, box)
    assert result == "stopped" and reason.startswith("misconfigured") and lessons.QUOTES_TEST in reason
    assert "basket" not in reason and box.opened == []
    assert "basket" not in json.dumps([each.body for each in events(lane)])


@pytest.mark.parametrize("file, why", [
    ("spec/lessons.md", "inside a spec folder"), ("holdouts/lessons.md", "inside hidden tests"),
    (".airlock/lessons.md", "inside .airlock"), ("token", "a credential file")])
def test_a_lessons_file_in_the_spec_the_hidden_tests_the_records_or_a_credential_is_refused(lane, file, why):
    text = LANE.replace("file: lessons.md", f"file: {file}").replace(
        "    graph:      default\n", "    graph:      default\n    credential: {kind: subscription, file: token}\n", 1)
    (lane / "lanes.yaml").write_text(text)
    (lane / ".airlock").mkdir()
    (lane / file).write_text(ADVICE)
    assert [each for each in problems(lane) if each.startswith("lane toy: lessons.file is") and why in each]


def test_check_says_when_the_lessons_file_is_not_there_yet_and_does_not_refuse_it(lane):
    (lane / "lessons.md").unlink()
    assert not [each for each in problems(lane) if "lessons" in each]
    assert [each for each in checks.notes(lane / "lanes.yaml") if "is not there yet" in each]


def test_check_refuses_a_drafter_with_no_price_or_a_cap_above_the_ticket_s(lane, monkeypatch):
    (lane / "token").write_text("x")
    (lane / "lanes.yaml").write_text(LANE.replace("usd: 0.30", "usd: 9.00").replace("model: test-model, usd", "model: no-such, usd")
                                     .replace("    graph:      default\n",
                                              "    graph:      default\n    credential: {kind: subscription, file: token}\n", 1))
    said = problems(lane)
    assert any("lessons.model no-such has no price" in each for each in said)
    assert any("lessons.usd ($9.00) is above ticket_usd ($2.00)" in each for each in said)


def test_a_graph_may_not_name_the_drafting_stage(lane):
    (lane / "lanes.yaml").write_text(LANE.replace("converged: [{stage: deliver}]",
                                                  "converged: [{stage: deliver}, {stage: draft_lessons}]"))
    assert any("sets `lessons`; leave it out of the graph" in each for each in problems(lane))


def test_the_lane_s_file_is_found_beside_the_lane_file_and_a_cap_must_be_a_real_sum(lane):
    held = lanes.load(lane / "lanes.yaml").lanes["toy"].lessons
    assert held.file == lane / "lessons.md" and held.usd == 0.30
    for bad in ("0", "-1", ".inf", ".nan"):
        (lane / "lanes.yaml").write_text(LANE.replace("usd: 0.30", f"usd: {bad}"))
        with pytest.raises(lanes.LaneError):
            lanes.load(lane / "lanes.yaml")


# What is recorded and shown

def test_prepare_records_the_hash_of_the_lessons_and_a_changed_file_changes_it(lane, box):
    passing(box)
    go(lane, box)
    (lane / "lessons.md").write_text("Another.\n")
    passing(box)
    go(lane, box, "T-001")
    first, second = (finished(lane, "prepare", run)[0]["output"]["lessons_hash"] for run in ("T-001-1", "T-001-2"))
    assert first == "sha256:" + hashlib.sha256(ADVICE.encode()).hexdigest() != second


def test_the_report_and_the_export_give_the_start_of_the_hash_and_never_the_text(lane, box):
    passing(box)
    go(lane, box)
    short = hashlib.sha256(ADVICE.encode()).hexdigest()[:12]
    ledger = Ledger(lane / ".airlock" / "ledger.db", readonly=True)
    run = ledger.run("T-001-1")
    ledger.close()
    said = report.report_text(run, events(lane))
    made = view.export(run, events(lane), title="t", body="b", forge="local", graph=None)
    assert f"The workers were given the owner's lessons (hash {short})." in said and made["run"]["lessons"] == short
    assert "formatter" not in said and "formatter" not in json.dumps(made)


# What is counted, with no model

def test_the_same_failed_ci_step_on_two_tickets_starts_the_drafter(lane, box):
    happened(lane, "T-000", red_ci())
    happened(lane, "T-00A", red_ci())
    passing(box, drafts())
    assert go(lane, box) == ("T-001-1", "passed", "")
    (said,) = finished(lane, "draft_lessons")
    assert said["output"]["suggested"] == 1
    assert [(each["kind"], each["tickets"]) for each in said["output"]["repeats"]] == [("ci_step", ["T-000", "T-00A"])]


def test_the_same_failed_ci_step_twice_on_one_ticket_or_on_another_lane_does_not_start_the_drafter(lane, box):
    happened(lane, "T-000", red_ci(), red_ci())
    happened(lane, "T-000", red_ci())
    happened(lane, "T-00A", red_ci("mypy"))
    happened(lane, "T-00B", red_ci(), lane="other")
    passing(box)
    go(lane, box)
    assert finished(lane, "draft_lessons") == [] and len(box.opened) == 1


REPEATS = {
    "refused_word": ({"stage": "collect", "signal": "no_commit", "output": {"refused": "words", "word": "airlock"}}, "airlock"),
    "refused_path": ({"stage": "collect", "signal": "no_commit", "output": {"refused": "protected", "path": "ci.yml"}}, "ci.yml"),
    "refused_ci": ({"stage": "collect", "signal": "no_commit", "output": {"refused": "workflows"}}, ""),
    "first_build": ({"stage": "validate", "signal": "build_failed"}, ""),
}


@pytest.mark.parametrize("kind", REPEATS)
def test_what_happened_on_two_tickets_is_counted_by_its_kind(lane, kind):
    for ticket in ("T-000", "T-00A"):
        happened(lane, ticket, REPEATS[kind][0])
    (found,) = due(lane)
    assert (found.kind, found.what, found.tickets) == (kind, REPEATS[kind][1], ["T-000", "T-00A"])


def fault(project, ticket, kind):
    run_id = happened(project, ticket)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    ledger.add(run_id, "fault", {"stage": "implement", "iteration": 1, "kind": kind, "detail": "", "response": "fail"})
    ledger.close()


def test_the_same_fault_ending_an_attempt_on_two_tickets_is_counted(lane):
    fault(lane, "T-000", "over_budget")
    fault(lane, "T-00A", "over_budget")
    (found,) = due(lane)
    assert (found.kind, found.what) == ("fault", "over_budget")


def test_a_build_that_failed_after_the_first_attempt_and_a_fault_no_worker_caused_are_not_counted(lane):
    for ticket in ("T-000", "T-00A"):
        happened(lane, ticket, {"stage": "validate", "signal": "build_failed", "iteration": 2})
        fault(lane, ticket, "connection_lost")
    assert due(lane) == []


def test_the_same_feedback_on_two_tickets_is_counted_whatever_its_spacing(lane):
    for ticket, text in (("T-000", "Use the  shared helper.\n"), ("T-00A", "use the shared helper.")):
        run_id = happened(lane, ticket)
        (lane / ".airlock" / "runs" / run_id / "feedback-2.md").write_text(text)
        ledger = Ledger(lane / ".airlock" / "ledger.db")
        ledger.add(run_id, "feedback", {"round": 2, "file": "feedback-2.md", "from_iteration": 2,
                                        "hash": "sha256:" + hashlib.sha256(text.encode()).hexdigest()})
        ledger.close()
    (found,) = due(lane)
    assert found.kind == "feedback" and found.tickets == ["T-000", "T-00A"]


def test_a_repeat_already_drafted_for_waits_for_a_further_ticket(lane, box):
    happened(lane, "T-000", red_ci())
    happened(lane, "T-00A", red_ci())
    passing(box, drafts())
    go(lane, box)
    assert due(lane) == []
    happened(lane, "T-000", red_ci())       # a ticket it was already seen on
    assert due(lane) == []
    happened(lane, "T-00B", red_ci())
    assert [each.tickets for each in due(lane)] == [["T-000", "T-00A", "T-00B"]]


# The drafter

@pytest.fixture
def repeated(lane):
    """Two earlier tickets whose CI failed at the same step."""
    happened(lane, "T-000", red_ci())
    happened(lane, "T-00A", red_ci())
    return lane


def test_the_drafter_is_given_what_happened_what_was_said_and_the_lessons_and_no_hidden_test(lane, box):
    happened(lane, "T-000", {"stage": "validate", "signal": "build_failed"})
    seen = {}

    def looks(root, command):
        seen.update({str(file.relative_to(root)): file.read_text() for file in root.rglob("*") if file.is_file()})
        return drafts()(root, command)

    box.rounds += [commits("a.py", text="I wrote a."), commits("b.py", text="I mended b."),
                   commits("c.py", text="I mended c."), looks]
    box.cards += [BuildFailed("the build ended with status 1"), NOT_MET, MET]
    assert go(lane, box)[1] == "passed"
    assert finished(lane, "draft_lessons")[0]["output"]["suggested"] == 1
    run = "evidence/runs/T-001-1"
    assert set(seen) == {"evidence/lessons.md", "evidence/repeats.json", f"{run}/attempt-1-told.md",
                         f"{run}/attempt-2-told.md", *(f"{run}/attempt-{each}-summary.md" for each in (1, 2, 3))}
    assert seen["evidence/lessons.md"] == ADVICE and seen[f"{run}/attempt-1-summary.md"].strip() == "I wrote a."
    (repeat,) = json.loads(seen["evidence/repeats.json"])
    assert repeat == {"happened": lessons.KINDS["first_build"], "what": "", "tickets": ["T-000", "T-001"],
                      "runs": ["T-000-1", "T-001-1"]}
    everything = "\n".join(seen.values())
    for hidden in (SECRET_LINE, "SCN-secret", "expected 11.70", "basket", "as the host keeps it"):
        assert hidden not in everything
    opened = box.opened[-1]
    assert opened["role"] == "drafter" and opened["image"] == "airlock-reader:test" and opened["files"] == ["evidence"]


def test_what_workers_were_told_is_given_to_the_drafter_in_the_words_they_had(lane, box):
    box.rounds += [commits("a.py"), commits("b.py")]
    box.cards += [NOT_MET, MET]
    go(lane, box)
    (iteration, told), = lessons.crossed(events(lane), "local")
    assert iteration == 1 and told and told in prompts(box)[1]


def test_the_drafter_has_the_readers_tools_the_lane_s_model_and_no_web_search(repeated, box):
    passing(box, drafts())
    go(repeated, box)
    command = box.commands[-1]
    assert command[command.index("-p") + 1] == crossing.drafter_prompt()
    assert command[command.index("--model") + 1] == "test-model"
    said = " ".join(command)
    assert all(each in said for each in worker.READER_TOOLS)
    offered = command[command.index("--tools") + 1]
    assert "WebSearch" not in offered and "WebFetch" not in offered


def test_a_draft_waits_for_the_owner_and_the_lessons_file_is_left_alone(repeated, box):
    passing(box, drafts())
    go(repeated, box)
    held = (repeated / ".airlock" / "lessons-suggested.md").read_text()
    assert held == lessons.HEAD + "## From T-001-1, lane toy\n\n" + DRAFT
    assert (repeated / "lessons.md").read_text() == ADVICE
    assert lessons.waiting(repeated / ".airlock", "toy") == 1 and lessons.waiting(repeated / ".airlock", "to") == 0


@pytest.mark.parametrize("text, reason", [
    ("- Mind AC-01. (T-000-1)\n", "hidden_detail"),
    (f"- Check that {SECRET_LINE}. (T-000-1)\n", "hidden_detail"),
    ("- See basket-07. (T-000-1)\n", "hidden_detail"),
    ("- Never print sk-secret-token. (T-000-1)\n", "credential"),
    ("# Lessons\n- One. (T-000-1)\n", "not_a_list"),
    ("- a\n- b\n- c\n- d\n- e\n- f\n", "not_a_list"),
    (b"- \xff\n", "not_plain"), ("- " + "x" * 9000, "too_large"), ("", "none_suggested"), (None, "nothing_written")])
def test_a_draft_that_may_not_be_kept_is_not_written_and_the_run_still_passes(repeated, box, text, reason):
    box.secret = "sk-secret-token"
    passing(box, drafts(text))
    assert go(repeated, box) == ("T-001-1", "passed", "")
    output = finished(repeated, "draft_lessons")[0]["output"]
    assert (output["reason"], output["suggested"], output["settled"]) == (reason, 0, True)
    assert not (repeated / ".airlock" / "lessons-suggested.md").exists()
    if reason in ("hidden_detail", "credential"):
        assert not list((repeated / ".airlock" / "runs" / "T-001-1").rglob("draft.md"))
        assert "basket" not in json.dumps(output) and "AC-01" not in json.dumps(output)
    assert due(repeated) == []      # the drafter had its say


def test_the_drafter_is_not_started_when_less_than_its_cap_is_left_and_is_tried_again_later(repeated, box):
    box.rounds += [commits("thing.py", cost=1.80)]
    box.cards += [MET]
    assert go(repeated, box)[1] == "passed"
    output = finished(repeated, "draft_lessons")[0]["output"]
    assert output["reason"] == "budget" and output["settled"] is False and len(box.opened) == 1
    assert len(due(repeated)) == 1


def test_the_drafter_s_cost_counts_towards_the_run(repeated, box):
    passing(box, drafts(cost=0.07))
    go(repeated, box)
    assert finished(repeated, "draft_lessons")[0]["cost_usd"] == 0.07
    assert summarise(events(repeated)).cost_usd == pytest.approx(0.17)


def test_a_drafter_that_cannot_start_or_breaks_changes_nothing_about_how_the_run_ended(repeated, box, monkeypatch):
    passing(box)
    monkeypatch.setattr(draft_lessons, "_given", lambda *given: 1 / 0)
    assert go(repeated, box) == ("T-001-1", "passed", "")
    assert finished(repeated, "draft_lessons")[0]["output"]["reason"] == "error" and len(due(repeated)) == 1
    monkeypatch.undo()


def test_a_count_that_goes_wrong_changes_nothing_about_how_the_run_ended(lane, box, monkeypatch):
    passing(box)
    monkeypatch.setattr(lessons, "due", lambda *given: 1 / 0)
    assert go(lane, box) == ("T-001-1", "passed", "")
    assert [each.body for each in events(lane) if each.kind == "lessons_failed"] == [{"error": "ZeroDivisionError"}]
    assert events(lane)[-1].kind == "run_closed"


def test_a_stopped_run_drafts_nothing_and_a_failed_one_does(repeated, box):
    (repeated / "lessons.md").write_text("See basket-07.")
    assert go(repeated, box)[1] == "stopped" and finished(repeated, "draft_lessons") == []
    (repeated / "lessons.md").write_text(ADVICE)
    box.rounds += [commits("a.py"), commits("b.py"), commits("c.py"), drafts()]
    box.cards += [NOT_MET] * 3
    assert go(repeated, box, "T-001")[1] == "failed"
    assert finished(repeated, "draft_lessons", "T-001-2")[0]["output"]["suggested"] == 1


def test_a_lane_without_lessons_drafts_nothing(project, box):
    happened(project, "T-000", red_ci())
    happened(project, "T-00A", red_ci())
    passing(box)
    go(project, box)
    assert finished(project, "draft_lessons") == [] and "lessons_failed" not in {e.kind for e in events(project)}


def test_the_suggestions_never_reach_a_later_worker(repeated, box):
    passing(box, drafts())
    go(repeated, box)
    passing(box)
    go(repeated, box, "T-001")
    assert "Run the build before you commit" not in prompts(box)[-1]
    worker_box = box.opened[-1]
    assert worker_box["spec"] == ["SPEC.md"] and "lessons-suggested.md" not in worker_box["files"]


def test_the_suggestions_stay_under_their_limit_with_the_oldest_dropped(tmp_path):
    for number in range(1, 12):
        lessons.suggest(tmp_path, f"T-{number:03}-1", "toy", "- " + "x" * 1000)
    held = (tmp_path / lessons.SUGGESTED).read_text()
    assert len(held.encode()) <= lessons.SUGGESTED_BYTES and held.startswith(lessons.HEAD)
    assert "From T-011-1" in held and "From T-001-1" not in held


def test_a_largest_draft_still_fits_in_the_suggestions(tmp_path):
    lessons.suggest(tmp_path, "T-" + "9" * 60, "l" * 60, "- " + "x" * (draft_lessons.MAX_BYTES - 2))
    assert (tmp_path / lessons.SUGGESTED).stat().st_size <= lessons.SUGGESTED_BYTES


def test_the_report_the_list_and_the_dashboard_say_how_many_suggestions_wait(repeated, box):
    passing(box, drafts())
    go(repeated, box)
    config = lanes.load(repeated / "lanes.yaml")
    ledger = Ledger(repeated / ".airlock" / "ledger.db", readonly=True)
    try:
        listed = report.list_text(config, ledger)
        said = report.report_text(ledger.run("T-001-1"), ledger.events("T-001-1"), waiting=1)
    finally:
        ledger.close()
    words = "1 suggested lesson waits for you in .airlock/lessons-suggested.md."
    assert words in listed and f"On this lane, {words}" in said
    assert "After the run, 1 lesson was drafted for you." in said
    assert serve.Site([config]).lessons() == [{"lane": "toy", "waiting": 1}]


def test_an_export_says_only_how_many_lessons_were_drafted(repeated, box):
    passing(box, drafts())
    go(repeated, box)
    ledger = Ledger(repeated / ".airlock" / "ledger.db", readonly=True)
    made = view.export(ledger.run("T-001-1"), ledger.events("T-001-1"), title="t", body="b", forge="local", graph=None)
    ledger.close()
    (item,) = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "draft_lessons"]
    assert (item["suggested"], item["undrafted"]) == (1, None)
    assert "Run the build" not in json.dumps(made) and "ruff" not in json.dumps(made)


def test_the_drafter_s_model_is_one_this_airlock_has_a_price_for():
    assert prices.find("claude-sonnet-5-5") is not None   # the one the documents show
