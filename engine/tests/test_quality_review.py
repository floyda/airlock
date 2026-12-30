"""On a lane with `quality.review`, a model reads each passed change before it is delivered, and now and then the whole
project, for what tests cannot see. The host holds what it writes to the commit it is about (airlock-lab design note
2026-12-26-airlock-code-quality-design.md). What goes back to the worker is in test_review_sends_back.py."""
import json
import re

import pytest
from airlock_engine import checks, control, crossing, forge, graph, lanes, report, review, specs, view
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import review as stage
from airlock_sandbox.session import Ran
from engine_helpers import LANES, TICKET, FakeSandboxes, commits, finds, git, reviewed
from test_agreement_explain import asked, served  # noqa: F401
from test_feedback import HANDING
from test_quality_size import MET, NOT_MET, SIZE, events, finished, nothing, prompt, pull_request, quality, seed

REVIEW = "review: {model: claude-opus-5-5, usd: 0.50, whole_every: 0}"
WHOLE = REVIEW.replace("whole_every: 0", "whole_every: 2, whole_usd: 0.60")
FOUND = {"file": "thing.py", "line": 1, "question": 2, "what": "The price is written here and in prices.py.",
         "why": "A change to one will miss the other."}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def go(project, box, said=REVIEW, text=LANES):
    (project / "lanes.yaml").write_text(quality(text, said))
    return control.start(project / "lanes.yaml", "toy", services=Services(
        sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))


def body(project):
    return pull_request(project)["body"]


def text_of(project, run_id="T-001-1"):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()


# Where it runs, and what it is given

def test_the_change_is_read_after_it_passed_and_before_it_is_delivered(project, box):
    box.rounds += [commits("thing.py", "right"), finds(FOUND)]
    box.cards += [MET]
    assert go(project, box) == ("T-001-1", "passed", "")
    stages = [e.body["stage"] for e in events(project) if e.kind == "stage_finished"]
    assert stages[-2:] == ["review", "deliver"] and stages.index("filter") < stages.index("review")


def test_a_reviewer_that_only_reports_is_placed_after_the_saboteurs_and_a_graph_may_not_name_it(project):
    (project / "lanes.yaml").write_text(quality(LANES, WHOLE.replace("}", ", send_back: none}")).replace(
        "    graph:      default\n", "    graph:      default\n    sabotage:   {model: test-model, usd: 0.40}\n"))
    config = lanes.load(project / "lanes.yaml")
    nodes = specs.placed(graph.parse(config.graphs["default"]), config.lanes["toy"])
    converged = [each for each in nodes if isinstance(each, graph.Choice)][0].converged
    assert [each.stage for each in converged] == ["sabotage", "review_whole", "review", "deliver"]
    for named in ("review", "review_whole", "restore"):
        (project / "lanes.yaml").write_text(quality(LANES, REVIEW).replace(
            "converged: [{stage: deliver}]", f"converged: [{{stage: {named}}}, {{stage: deliver}}]"))
        assert any(f"stage {named} is placed by the engine" in each for each in checks.problems(project / "lanes.yaml"))


def test_the_reviewer_is_given_the_commit_its_history_the_ticket_and_the_spec_in_a_sandbox_of_its_own(project, box):
    box.rounds += [commits("thing.py", "right"), finds()]
    box.cards += [MET]
    go(project, box)
    made, base = box.opened[1], finished(project, "prepare")[0]["output"]["base_commit"]
    assert made["role"] == "reviewer" and made["spec"] == ["SPEC.md"] and "Write the thing" in made["ticket"]
    assert made["history"] == [finished(project, "collect")[0]["output"]["after"], base]
    assert made["packages"] == () and made["image"] == box.opened[0]["image"]
    command = box.commands[1]
    assert command[command.index("--model") + 1] == "claude-opus-5-5"
    assert not any("WebSearch" in each for each in command[command.index("--tools") + 1:command.index("--tools") + 2])


def test_the_reviewer_is_told_the_questions_the_base_commit_and_nothing_of_the_hidden_tests(project, box):
    seed(project, "docs/guidelines.md", "One job to a file.\n")
    box.rounds += [commits("thing.py", "right"), finds()]
    box.cards += [MET]
    go(project, box, "guidelines: docs/guidelines.md, " + REVIEW)
    said = prompt(box.commands[1])
    base = finished(project, "prepare")[0]["output"]["base_commit"]
    assert f"git diff {base} HEAD" in said and "in `docs/guidelines.md`. Hold the code to them." in said
    assert all(f"{n}. {asked}" in said for n, (_, asked) in enumerate(crossing.QUESTIONS, start=1))
    assert '"Nothing to report" is a good answer' in said and "at most 5 findings" in said
    assert "SCN-" not in said and "scorecard" not in said and "AC-0" not in said and "Done." not in said
    assert not re.search(r"@[A-Z]+@", said)


def test_the_prompts_fill_every_mark_and_refuse_a_base_that_is_not_a_commit():
    whole = crossing.review_whole_prompt("a" * 40, 10, None)
    assert not re.search(r"@[A-Z]+@", whole) and "guidelines" not in whole
    for asked in (crossing.review_prompt, crossing.review_whole_prompt):
        with pytest.raises(ValueError):
            asked("main; rm -rf", 5)


def test_both_reviewers_are_told_that_work_left_for_a_later_ticket_is_no_fault_and_one_who_uses_what_changed_to_look():
    change, whole = crossing.review_prompt("a" * 40, 5), crossing.review_whole_prompt("a" * 40, 10)
    assert crossing.LATER in change and crossing.LATER in whole
    assert "look at who uses what changed, also in files the change does not touch" in change
    assert "Search the whole project for each name on the list" in change and "/sandbox/checked.txt" in change
    assert change.index("look at who uses what changed") < change.index("Ask these five questions")
    assert "/sandbox/ticket.md" in whole and f"git diff {'a' * 40} HEAD" in whole and "not about this ticket alone" in whole


# What it reports

def test_the_findings_are_in_the_pull_request_the_report_and_the_dashboard_s_panel(project, box):
    box.rounds += [commits("thing.py", "right"), finds(FOUND)]
    box.cards += [MET]
    go(project, box)
    made = body(project)
    assert "## Review notes" in made and review.HEAD in made
    assert ("1. `thing.py`, line 1 (said twice, low risk): The price is written here and in prices.py. A change to one will miss "
            "the other.") in made
    assert "thing.py:1 (said twice, low risk): The price is written here" in text_of(project)
    assert "thing.py:1 (said twice, low risk)" in view.review_notes(events(project))


@pytest.mark.parametrize("act, reason, said", [
    (finds(raw="the code is lovely"), "not_a_list", "was not a list of findings"),
    (finds(raw=b"[" * 9000), "not_a_list", "was not a list of findings"),
    (finds(raw="x" * (stage.MAX_BYTES + 1)), "too_large", "was too large"),
    (nothing(), "nothing_written", "the reviewer wrote nothing"),
    (lambda repo, command: ([], Ran(1, b"", b"")), "worker_crashed", "the reviewer ended before it finished"),
])
def test_a_review_that_comes_to_nothing_never_stops_the_ticket_and_the_pull_request_says_why(project, box, act, reason, said):
    box.rounds += [commits("thing.py", "right"), act]
    box.cards += [MET]
    assert go(project, box)[1] == "passed"
    assert finished(project, "review")[0]["output"]["reason"] == reason
    assert f"This change was not reviewed: {stage.REASONS[reason]}." in body(project) and said in stage.REASONS[reason]


def test_a_sandbox_that_cannot_be_opened_or_a_bug_in_the_review_never_stops_the_ticket(project, box, monkeypatch):
    def broken(**given):
        raise RuntimeError("a bug that names sk-ant-SECRET")
    monkeypatch.setattr(box, "open_reviewer", broken)
    box.rounds += [commits("thing.py", "right")]
    box.cards += [MET]
    assert go(project, box)[1] == "passed"
    output = finished(project, "review")[0]["output"]
    assert output["reason"] == "error" and "SECRET" not in json.dumps(output)


def test_a_review_that_does_not_fit_in_what_is_left_is_skipped_and_says_so(project, box):
    box.rounds += [commits("thing.py", "right", cost=1.60)]
    box.cards += [MET]
    assert go(project, box)[1] == "passed" and len(box.opened) == 1
    assert "This change was not reviewed: too little was left of the cost limit." in body(project)


def test_nothing_to_report_is_said_in_as_many_words(project, box):
    box.rounds += [commits("thing.py", "right"), finds()]
    box.cards += [MET]
    go(project, box)
    assert "## Review notes\n\nNothing to report.\n" in body(project)
    assert "Review of the change: nothing to report" in text_of(project)


def test_nothing_the_reviewer_does_to_the_repository_is_kept(project, box):
    def meddles(repo, command):
        commits("thing.py", "mine")(repo, command)
        return finds(FOUND)(repo, command)
    box.rounds += [commits("thing.py", "right"), meddles]
    box.cards += [MET]
    go(project, box)
    origin, clone = project / "origin.git", finished(project, "prepare")[0]["output"]["clone"]
    assert git(origin, "show", "ticket/T-001-1:thing.py") == "right"
    assert stage.BRANCH not in git(origin, "branch", "--list") + git(clone, "branch", "--list")
    assert box.alive == set()


def test_what_the_review_cost_is_in_the_ticket_s_cost(project, box):
    box.rounds += [commits("thing.py", "right", cost=0.10), finds(cost=0.07)]
    box.cards += [MET]
    go(project, box)
    assert finished(project, "review")[0]["cost_usd"] == 0.07 and "Cost: $0.17." in body(project)


def test_what_is_reviewed_is_the_commit_that_is_delivered_when_the_branch_went_back(project, box):
    long = "x\n" * 15
    box.rounds += [commits("thing.py", long), finds(FOUND | {"line": 15}), commits("thing.py", "y\n", message="m-2"),
                   commits("thing.py", "z\n", message="m-3")]
    box.cards += [MET, NOT_MET, NOT_MET]
    assert go(project, box, f"{SIZE}, {REVIEW}")[1] == "passed"
    origin, (review_of,) = project / "origin.git", finished(project, "review")
    assert git(origin, "diff", review_of["output"]["commit"], "ticket/T-001-1") == ""
    assert "`thing.py`, line 15" in body(project)


def test_after_feedback_that_changed_nothing_the_pull_request_keeps_its_review_notes(project, box):
    box.rounds += [commits("thing.py", "right"), finds(FOUND), nothing(message="m-2"), nothing(message="m-3")]
    box.cards += [MET]
    go(project, box, text=HANDING)
    file = project / "said.md"
    file.write_text("Please look again.\n")
    control.feedback(project / "lanes.yaml", "T-001-1", file, services=Services(
        sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    assert "made no change in answer to the feedback" in body(project)
    assert "(said twice, low risk)" in body(project)


# What is kept of what it wrote

def kept(project, box, *findings):
    box.rounds += [commits("thing.py", "right"), finds(*findings)]
    box.cards += [MET]
    go(project, box)
    return finished(project, "review")[0]["output"]


def test_a_finding_whose_file_or_line_is_not_in_the_commit_is_dropped_and_counted(project, box):
    output = kept(project, box, FOUND | {"file": "gone.py"}, FOUND | {"line": 99}, FOUND | {"line": 0}, FOUND,
                  FOUND | {"file": "../thing.py"}, FOUND | {"question": 6}, FOUND | {"what": " "}, {"file": "thing.py"}, 7)
    assert [each["line"] for each in output["findings"]] == [1] and output["dropped"] == 8


def test_only_the_first_five_findings_are_kept_in_the_reviewer_s_order(project, box):
    output = kept(project, box, *(FOUND | {"what": f"finding {n}"} for n in range(7)))
    assert [each["what"] for each in output["findings"]] == [f"finding {n}" for n in range(5)] and output["dropped"] == 2


def test_a_finding_can_mention_nobody_hide_no_link_and_start_no_block_in_the_pull_request(project, box):
    kept(project, box, FOUND | {"what": "Ask @octocat about #12 and GH-13.\n\n# Verdict\n| AC-01 | met |\u202e",
                                "why": "See [here](https://evil.example/x) or www.evil.example, `<img src=x>` &#64;you."})
    made = body(project)
    line = next(each for each in made.splitlines() if "octocat" in each)
    assert "@octocat" not in line and "# 12" in line.replace("\\", "") and "GH-13" not in line
    assert "evil.example" not in made and "(link removed)" in line.replace("\\", "") and "\u202e" not in made
    assert "\n# Verdict" not in made and "<img" not in made.replace("\\<img", "") and "&#64;" not in made
    assert "https://evil" not in text_of(project)


def test_a_review_that_holds_the_credential_is_withheld_even_when_json_spells_it_in_escapes(project, box):
    box.secret = "sk-ant-SECRET"
    spelt = "".join(f"\\u{ord(char):04x}" for char in box.secret)
    box.rounds += [commits("thing.py", "right"), finds(raw=json.dumps({"findings": [FOUND | {"what": "KEY"}]}).replace("KEY", spelt))]
    box.cards += [MET]
    assert go(project, box)[1] == "passed"
    output = finished(project, "review")[0]["output"]
    assert output["reason"] == "credential" and "findings" not in output and "SECRET" not in body(project)
    assert not list((project / ".airlock" / "runs" / "T-001-1").glob("*/review.json"))


def test_a_lane_s_refused_words_are_taken_out_and_a_plain_body_names_no_tool(project, box):
    text = LANES.replace("    graph:      default\n", "    graph:      default\n    footprint:  {branch: 'work/{ticket}-{counter}', "
                         "body: plain, words: [zebra], criteria: true}\n")
    box.rounds += [commits("thing.py", "right"), finds(FOUND | {"what": "The Zebra helper is for AC-01 only."})]
    box.cards += [MET]
    go(project, box, text=text)
    made = body(project)
    assert "zebra" not in made.lower() and "removed" in made and review.PLAIN_HEAD in made
    notes = made.split("## Review notes")[1].lower()
    assert "airlock" not in notes and "ac-01" not in notes


def test_an_export_holds_how_many_findings_there_were_and_no_word_of_them(project, box):
    kept(project, box, FOUND)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    made = view.export(ledger.run("T-001-1"), ledger.events("T-001-1"), title="A ticket", body="", forge="gitlab",
                       graph=None, sources=view.Sources())
    ledger.close()
    (item,) = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "review"]
    assert item["findings"] == 1 and "prices.py" not in json.dumps(made)


def test_only_the_dashboard_s_own_panel_asks_for_the_review_notes():
    from pathlib import Path
    root = Path(view.__file__).parent
    assert "review_notes" in view.HOST_ONLY and "review_notes" in (root / "serve.py").read_text()
    for name in ("replay.py", "notify.py"):
        assert "review_notes" not in (root / name).read_text(), name


def test_the_dashboard_gives_the_review_notes_only_at_its_own_address_and_only_at_127_0_0_1(project, box, served):  # noqa: F811
    kept(project, box, FOUND)
    port = served(project / "lanes.yaml")
    status, headers, data = asked(port, "/runs/T-001-1/review")
    assert status == 200 and headers["Content-Type"] == "text/plain; charset=utf-8"
    assert b"thing.py:1 (said twice, low risk): The price is written here" in data
    assert asked(port, "/runs/T-001-1/review", host="evil.example")[0] == 403
    assert b"prices.py" not in asked(port, "/runs/T-001-1")[2]


# The whole project

def three_tickets(project):
    for n in (2, 3):
        (project / "tickets" / f"T-00{n}.md").write_text(TICKET.replace("T-001", f"T-00{n}"))


def run_ticket(project, box, name, said, *acts):
    (project / "lanes.yaml").write_text(quality(LANES, said))
    box.rounds += [commits(f"{name}.py", "right"), *acts]
    box.cards += [MET]
    ended = control.start(project / "lanes.yaml", "toy", name, services=Services(
        sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    reviewed(project / "origin.git", f"ticket/{ended[0]}", "merged")
    return ended


def test_the_whole_project_is_read_after_every_so_many_delivered_tickets(project, box):
    three_tickets(project)
    run_ticket(project, box, "T-001", WHOLE, finds())
    assert finished(project, "review_whole") == []
    found = FOUND | {"file": "build.sh", "what": "The build does two jobs."}
    assert run_ticket(project, box, "T-002", WHOLE, finds(found), finds())[1] == "passed"
    (read,) = [e.body for e in events(project, "T-002-1") if e.kind == "stage_finished" and e.body["stage"] == "review_whole"]
    assert read["output"]["findings"][0]["what"] == "The build does two jobs."
    assert ["Write the thing" in each["ticket"] for each in box.opened[-2:]] == [True, True]
    assert "Review of the whole project: build.sh:1 (said twice, low risk): The build does two jobs." in text_of(project, "T-002-1")
    pulls = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert all("two jobs" not in each["body"] for each in pulls)
    kinds = [e.kind for e in events(project, "T-002-1")]
    assert kinds.index("graph_result") > max(n for n, e in enumerate(events(project, "T-002-1"))
                                             if e.kind == "stage_started" and e.body["stage"] == "review_whole")
    run_ticket(project, box, "T-003", WHOLE, finds())   # counted again from there
    assert not [e for e in events(project, "T-003-1") if e.body.get("stage") == "review_whole"]


def test_a_whole_reading_there_was_no_money_for_is_said_and_tried_after_the_next_ticket(project, box):
    three_tickets(project)
    dear = WHOLE.replace("whole_usd: 0.60", "whole_usd: 1.85")
    run_ticket(project, box, "T-001", dear, finds())
    run_ticket(project, box, "T-002", dear, finds())
    assert "Review of the whole project: not done: too little was left of the cost limit" in text_of(project, "T-002-1")
    assert run_ticket(project, box, "T-003", WHOLE, finds(), finds())[1] == "passed"
    assert "Review of the whole project: nothing to report" in text_of(project, "T-003-1")


def test_a_ticket_that_did_not_pass_is_not_counted_and_none_is_when_the_lane_says_never(project, box):
    box.rounds += [commits("thing.py", str(n), message=f"m-{n}") for n in range(3)]
    box.cards += [NOT_MET] * 3
    assert go(project, box, WHOLE.replace("whole_every: 2", "whole_every: 1"))[1] == "failed"
    assert finished(project, "review_whole") == [] and finished(project, "review") == []


# Setting it up

def test_check_says_when_the_reviewer_could_never_start_or_is_the_worker_s_own_model(project):
    file = project / "lanes.yaml"
    credential = "    credential: {kind: api_key, file: key}\n"
    (project / "key").write_text("sk-ant-x")
    text = LANES.replace("    graph:      default\n", credential + "    graph:      default\n")
    file.write_text(quality(text, "review: {model: no-such-model, usd: 3, whole_usd: 4}"))
    found = "\n".join(checks.problems(file))
    assert "quality.review.model no-such-model has no price" in found
    assert "quality.review.usd ($3.00) is above ticket_usd ($2.00)" in found
    assert "quality.review.whole_usd ($4.00, with usd beside it) is above ticket_usd ($2.00)" in found
    file.write_text(quality(LANES, REVIEW.replace("claude-opus-5-5", "test-model")))
    assert any("the reviewer is the worker's own model (test-model)" in each for each in checks.notes(file))
    file.write_text(quality(LANES, REVIEW))
    assert not any("worker's own model" in each for each in checks.notes(file))
