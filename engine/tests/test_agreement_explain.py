"""The explainer of a handed-back agreement run: one more worker, in a fresh sandbox, given the spec, the format and the
cases that did not agree with each reader's answer by number, writing a report the owner reads on the host. It never
changes the run's result, and nothing it wrote reaches a reader, a notification or an export."""
import json

import pytest

from airlock_engine import control, forge, lanes
from airlock_engine.context import Services
from airlock_engine.summary import summarise
from engine_helpers import FakeMeter, FakeSandboxes, Ran, answers, hangs, says
from test_agreement import events, project_with
from test_agreement_lanes import AGREE

EXPLAIN = AGREE.replace("readers: [", "explain: {model: claude-sonnet-5-5, usd: 0.50}\n      readers: [")
REPORT = "# Why they disagreed\n\nEXPLANATION-MARKER-5b7e: case-2 turns on section 3.\n"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box, meter=None):
    return Services(sandboxes=box, forge=forge.Local(), meter=meter)


def explains(text: str | bytes = REPORT, **said):
    """The explainer's round: it writes /sandbox/explanation.md, then prints what a worker does."""
    def act(root, command):
        (root / "explanation.md").write_bytes(text.encode() if isinstance(text, str) else text)
        return says(**said), Ran(0, b"", b"")
    return act


def disagree(box, cost=0.10):
    box.rounds += [answers({"case-1": "1", "case-2": "2"}, cost=cost), answers({"case-1": "1", "case-2": "3"}, cost=cost)]


def handed_back(project, box, *, text=EXPLAIN, explainer=None, meter=None):
    path = project_with(project, text=text)
    disagree(box)
    if explainer is not None:
        box.rounds.append(explainer)
    run_id, result, reason = control.start(path, "agree-tests", services=services(box, meter))
    return path, run_id, result, reason


def finished(project, run_id, stage="explain"):
    return [each.body for each in events(project, run_id) if each.kind == "stage_finished" and each.body["stage"] == stage]


def chunk_folder(project, run_id):
    return project / "answers" / "chunk-01" / run_id


def test_a_lane_with_explain_takes_a_model_and_a_cost_cap(project):
    path = project_with(project, text=EXPLAIN)
    lane = lanes.load(path).agree["agree-tests"]
    assert (lane.agree.explain.model, lane.agree.explain.usd) == ("claude-sonnet-5-5", 0.50)


def test_an_explain_cost_cap_of_zero_or_less_is_refused(project):
    with pytest.raises(lanes.LaneError):
        lanes.load(project_with(project, text=EXPLAIN.replace("usd: 0.50", "usd: 0")))


def test_a_lane_with_no_explain_key_keeps_its_graph(project):
    from airlock_engine import agreement
    assert agreement.graph(2) == agreement.graph(2, explain=False)
    assert lanes.load(project_with(project)).agree["agree-tests"].agree.explain is None


def test_a_handed_back_run_with_explain_runs_the_explainer_once_and_is_still_handed_back(project, box):
    _, run_id, result, reason = handed_back(project, box, explainer=explains())
    assert (result, reason) == ("failed", "not_agreed")
    assert [o["role"] for o in box.opened] == ["reader", "reader", "explainer"], finished(project, run_id)[0]["output"]["reason"]
    [done] = finished(project, run_id)
    assert done["signal"] == "done" and done["output"]["explained"] is True
    assert (chunk_folder(project, run_id) / "explanation-1.md").read_text() == REPORT


def test_a_run_that_agrees_never_runs_the_explainer(project, box):
    path = project_with(project, text=EXPLAIN)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "passed" and finished(project, run_id) == []
    assert [o["role"] for o in box.opened] == ["reader", "reader"]


def test_a_lane_with_no_explain_key_never_runs_it(project, box):
    _, run_id, result, _ = handed_back(project, box, text=AGREE)
    assert result == "failed" and finished(project, run_id) == []
    assert len(box.opened) == 2 and box.rounds == []


def test_the_explainer_is_given_the_spec_the_format_and_the_cases_that_did_not_agree_and_nothing_else(project, box):
    (project / "notes").mkdir()
    _, run_id, _, _ = handed_back(project, box, explainer=explains())
    opened = box.opened[2]
    assert opened["files"] == ["answer.schema.json", "disagreements", "spec"]
    root = opened["root"]
    assert sorted(p.name for p in (root / "disagreements").iterdir()) == ["case-2.json"]
    given = json.loads((root / "disagreements" / "case-2.json").read_text())
    assert given == {"case": "case-2", "input": "input case-2\n",
                     "readers": [{"reader": 1, "answer": 2}, {"reader": 2, "answer": 3}]}
    assert opened["credential"] is not None


def test_readers_are_named_by_number_never_by_model_in_what_the_explainer_is_given(project, box):
    handed_back(project, box, explainer=explains())
    root = box.opened[2]["root"]
    for file in root.rglob("*"):
        if file.is_file():
            assert b"claude-" not in file.read_bytes(), file
    prompt = box.commands[2][box.commands[2].index("-p") + 1]
    assert "claude-opus" not in prompt and "claude-sonnet" not in prompt


def test_the_explainer_runs_the_lanes_model_with_the_fixed_prompt_and_web_search_off(project, box):
    from airlock_engine import crossing
    handed_back(project, box, explainer=explains())
    command = box.commands[2]
    assert command[command.index("--model") + 1] == "claude-sonnet-5-5"
    assert command[command.index("-p") + 1] == crossing.explainer_prompt()
    assert "WebSearch" in " ".join(command) and "WebFetch" in " ".join(command)


def test_the_explanation_is_written_beside_the_disagreements_report_and_nothing_the_explainer_wrote_is_run(project, box):
    script = "#!/bin/sh\ntouch /tmp/ran-by-host\n"
    _, run_id, _, _ = handed_back(project, box, explainer=explains(script))
    folder = chunk_folder(project, run_id)
    assert sorted(p.name for p in folder.iterdir()) == ["disagreements-1.json", "explanation-1.md"]
    written = folder / "explanation-1.md"
    assert written.read_text() == script and not written.stat().st_mode & 0o111


def test_an_explanation_over_32_kb_is_refused_and_the_run_is_still_handed_back(project, box):
    _, run_id, result, reason = handed_back(project, box, explainer=explains("x" * (32 * 1024 + 1)))
    assert (result, reason) == ("failed", "not_agreed")
    [done] = finished(project, run_id)
    assert done["output"]["explained"] is False and done["output"]["reason"] == "too_large"
    assert not (chunk_folder(project, run_id) / "explanation-1.md").exists()


def test_an_explainer_that_writes_nothing_leaves_the_run_handed_back_with_its_reason(project, box):
    _, run_id, result, _ = handed_back(project, box, explainer=lambda root, command: (says(), Ran(0, b"", b"")))
    assert result == "failed"
    assert finished(project, run_id)[0]["output"]["reason"] == "nothing_written"


def test_an_explainer_that_times_out_leaves_the_run_handed_back_with_its_reason(project, box):
    _, run_id, result, reason = handed_back(project, box, explainer=hangs())
    assert (result, reason) == ("failed", "not_agreed")
    assert finished(project, run_id)[0]["output"]["reason"] == "timed_out"


def test_an_explainer_whose_sandbox_cannot_open_leaves_the_run_handed_back_with_its_reason(project, box, monkeypatch):
    def refuse(**given):
        from airlock_sandbox.openshell import SandboxError
        raise SandboxError("no capacity")
    monkeypatch.setattr(box, "open_explainer", refuse)
    _, run_id, result, reason = handed_back(project, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert finished(project, run_id)[0]["output"] == {**finished(project, run_id)[0]["output"],
                                                      "explained": False, "reason": "sandbox_failed"}


def test_an_explanation_holding_the_credential_is_withheld(project, box):
    box.secret = "sk-secret-token"
    _, run_id, result, _ = handed_back(project, box, explainer=explains("it says sk-secret-token here\n"))
    assert result == "failed"
    assert finished(project, run_id)[0]["output"]["reason"] == "credential"
    assert not (chunk_folder(project, run_id) / "explanation-1.md").exists()


def test_the_explainer_does_not_start_when_less_than_its_cap_is_left_of_the_runs_limit(project, box):
    text = EXPLAIN.replace("ticket_usd: 2.00", "ticket_usd: 0.60")
    _, run_id, result, reason = handed_back(project, box, text=text)
    assert (result, reason) == ("failed", "not_agreed")
    assert [o["role"] for o in box.opened] == ["reader", "reader"]
    assert finished(project, run_id)[0]["output"]["reason"] == "budget"


def test_the_explainers_cost_counts_towards_the_runs_limit(project, box):
    _, run_id, _, _ = handed_back(project, box, explainer=explains(cost=0.07))
    [done] = finished(project, run_id)
    assert done["cost_usd"] == pytest.approx(0.07)
    assert summarise(events(project, run_id)).cost_usd == pytest.approx(0.27)


def test_the_explainer_is_stopped_at_its_own_cap(project, box, monkeypatch):
    from airlock_engine.stages import implement
    caps = []
    real = implement._work

    def spy(ctx, argv, reader, spend, limit_usd=None):
        caps.append(limit_usd)
        return real(ctx, argv, reader, spend, limit_usd=limit_usd)
    monkeypatch.setattr(implement, "_work", spy)
    handed_back(project, box, explainer=explains())
    assert caps[-1] == pytest.approx(0.50)


def test_the_explainers_sandbox_is_named_at_the_meter_on_a_metered_lane(project, box):
    meter = FakeMeter()
    text = EXPLAIN.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}")
    _, run_id, result, _ = handed_back(project, box, text=text, explainer=explains(), meter=meter)
    assert result == "failed"
    names = [name for name, _ in meter.beats]
    assert any(name.startswith("airlock-explainer") for name in names)
    assert box.opened[2]["meter"]["web_search"] is False


def test_no_reader_in_a_later_round_is_given_the_explanation(project, box):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("fixed section 3\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    result, _ = control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert result == "passed"
    for opened in box.opened[3:]:
        for file in opened["root"].rglob("*"):
            if file.is_file():
                assert b"EXPLANATION-MARKER" not in file.read_bytes(), file
    for command in box.commands[3:]:
        assert all("EXPLANATION-MARKER" not in word for word in command)


def test_with_more_than_50_cases_not_agreed_the_explainer_is_given_50_and_the_first_line_says_how_many_were_left_out(
        project, box):
    path = project_with(project, text=EXPLAIN)
    ids = [f"case-{n:02d}" for n in range(1, 56)]
    for ident in ids:
        (project / "cases" / "chunk-01" / ident).write_text("{}")
    ids = sorted(["case-1", "case-2", *ids])
    undecided = json.dumps({"undecided": "the spec is silent"})
    first = {ident: undecided if ident == "case-01" else "1" for ident in ids}
    second = {ident: "2" for ident in ids}
    box.rounds += [answers(first), answers(second), explains()]
    run_id, result, _ = control.start(path, "agree-tests", services=services(box))
    assert result == "failed"
    given = sorted(p.name for p in (box.opened[2]["root"] / "disagreements").iterdir())
    assert len(given) == 50 and "case-01.json" not in given   # the undecided case comes after the disagreed ones
    text = (chunk_folder(project, run_id) / "explanation-1.md").read_text()
    assert text.splitlines()[0] == ("7 cases that did not agree were left out; the explainer was given the first 50.")
    assert text.endswith(REPORT)
    assert finished(project, run_id)[0]["output"]["left_out"] == 7


def test_the_ledger_of_an_explained_run_holds_no_word_of_the_explanation_or_a_case(project, box):
    _, run_id, _, _ = handed_back(project, box, explainer=explains())
    for event in events(project, run_id):
        said = json.dumps(event.body)
        assert "EXPLANATION-MARKER" not in said and "input case-2" not in said
