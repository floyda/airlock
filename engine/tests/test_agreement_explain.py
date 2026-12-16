"""The explainer of a handed-back agreement run: one more worker, in a fresh sandbox, given the spec, the format and the
cases that did not agree with each reader's answer by number, writing a report the owner reads on the host. It never
changes the run's result, and nothing it wrote reaches a reader, a notification or an export."""
import json

import pytest

from airlock_engine import control, forge, lanes
from airlock_engine.context import Services
from airlock_engine.summary import summarise
from engine_helpers import FakeMeter, FakeSandboxes, Ran, answers, edit_spec, hangs, says, spec_checkout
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
    spec_checkout(project / "spec")
    (project / "token").write_text("made-up-token-0123456789\n")   # read only to scan what is shown for it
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


def test_the_explainer_is_given_one_more_turn_for_each_32_kb_of_disagreements_it_is_handed(project, box):
    from airlock_engine.stages import explain
    handed_back(project, box, explainer=explains())
    command = box.commands[2]
    handed = sum(p.stat().st_size for p in (box.opened[2]["root"] / "disagreements").iterdir())
    assert int(command[command.index("--max-turns") + 1]) == explain.turns(handed) == 80   # small cases: as before
    assert explain.turns(128 * 1024) == 84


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
    assert any(name.startswith("airlock-why-") for name in names)
    assert box.opened[2]["meter"]["web_search"] is False


def test_no_reader_in_a_later_round_is_given_the_explanation(project, box):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    edit_spec(project / "spec")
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


def shown(project, run_id, kind):
    from airlock_engine import report
    from airlock_engine.ledger import Ledger
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        run = ledger.run(run_id)
        if kind == "status":
            return report.status_text(run, ledger.events(run_id), running=False)
        return report.report_text(run, ledger.events(run_id))
    finally:
        ledger.close()


def test_status_gives_the_explanations_path(project, box):
    _, run_id, _, _ = handed_back(project, box, explainer=explains())
    text = shown(project, run_id, "status")
    assert f"explanation: {chunk_folder(project, run_id) / 'explanation-1.md'}" in text
    assert "EXPLANATION-MARKER" not in text


def test_status_says_explained_no_and_why(project, box):
    _, run_id, _, _ = handed_back(project, box, explainer=explains("x" * (32 * 1024 + 1)))
    assert "explained: no (the explainer's report was over 32 KB)" in shown(project, run_id, "status")


def test_status_of_a_lane_without_explain_says_nothing_of_an_explanation(project, box):
    _, run_id, _, _ = handed_back(project, box, text=AGREE)
    assert "explain" not in shown(project, run_id, "status")


def test_report_prints_the_explanation_with_control_characters_escaped(project, box):
    _, run_id, _, _ = handed_back(project, box, explainer=explains("# Groups\n\x1b]0;owned\x07title \x1b[2Jcleared\n\ttabbed\r\n"))
    text = shown(project, run_id, "report")
    assert "\x1b" not in text and "\x07" not in text and "\r" not in text
    assert "Why they disagreed (" in text
    assert "\\x1b]0;owned\\x07title \\x1b[2Jcleared" in text and "    tabbed" in text and "# Groups" in text


def test_report_prints_the_latest_explanation_only(project, box):
    path, run_id, _, _ = handed_back(project, box, explainer=explains("first\n"))
    box.rounds.append(explains("second\n"))
    control.explain(path, run_id, services=services(box))
    text = shown(project, run_id, "report")
    assert "second" in text and "\nfirst" not in text


def test_airlock_explain_writes_a_new_file_and_leaves_the_earlier_one_as_it_was(project, box):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    box.rounds.append(explains("again\n"))
    said = control.explain(path, run_id, services=services(box))
    assert said["explained"] is True
    folder = chunk_folder(project, run_id)
    assert (folder / "explanation-1.md").read_text() == REPORT
    assert (folder / "explanation-1-2.md").read_text() == "again\n"
    box.rounds.append(explains("third\n"))
    control.explain(path, run_id, services=services(box))
    assert (folder / "explanation-1-3.md").read_text() == "third\n"


def test_airlock_explain_works_on_a_run_of_a_lane_that_had_no_explain_key_once_it_is_set(project, box):
    path, run_id, _, _ = handed_back(project, box, text=AGREE)
    path.write_text(path.read_text().replace(AGREE, EXPLAIN))
    box.rounds.append(explains())
    assert control.explain(path, run_id, services=services(box))["explained"] is True
    assert (chunk_folder(project, run_id) / "explanation-1-2.md").read_text() == REPORT


def test_airlock_explain_refuses_a_lane_with_no_explain_key(project, box):
    path, run_id, _, _ = handed_back(project, box, text=AGREE)
    with pytest.raises(control.CannotStart) as caught:
        control.explain(path, run_id, services=services(box))
    assert caught.value.problems == ["lane agree-tests has no explain setting; add explain: {model, usd} under agree"]


def test_airlock_explain_refuses_a_run_that_was_not_handed_back(project, box):
    path = project_with(project, text=EXPLAIN)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, _, _ = control.start(path, "agree-tests", services=services(box))
    with pytest.raises(control.CannotStart) as caught:
        control.explain(path, run_id, services=services(box))
    assert caught.value.problems == [f"run {run_id} was not handed back (passed); there is nothing to explain"]


def test_airlock_explain_refuses_a_run_that_is_not_there(project, box):
    path = project_with(project, text=EXPLAIN)
    with pytest.raises(control.CannotStart) as caught:
        control.explain(path, "no-such-run", services=services(box))
    assert caught.value.problems == ["there is no run no-such-run"]


def test_after_airlock_explain_the_run_is_still_handed_back_and_feedback_still_starts_a_round(project, box):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    box.rounds.append(explains("again\n"))
    control.explain(path, run_id, services=services(box))
    ended = summarise(events(project, run_id))
    assert (ended.result, ended.reason, ended.closed) == ("failed", "not_agreed", True)
    assert "give feedback" in shown(project, run_id, "status")
    edit_spec(project / "spec")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("fixed\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box)) == ("passed", "")


def test_airlock_explain_counts_its_cost_towards_the_runs_limit(project, box):
    text = EXPLAIN.replace("ticket_usd: 2.00", "ticket_usd: 0.80")
    path, run_id, _, _ = handed_back(project, box, text=text, explainer=explains(cost=0.20))
    box.rounds.append(explains(cost=0.20))
    said = control.explain(path, run_id, services=services(box))
    assert said["explained"] is False and said["reason"] == "budget"   # 0.40 spent, 0.40 left, the cap 0.50
    assert summarise(events(project, run_id)).cost_usd == pytest.approx(0.40)


def test_the_cli_runs_airlock_explain_and_says_where_the_report_is(project, box, monkeypatch, capsys):
    from airlock_engine import cli
    path, run_id, _, _ = handed_back(project, box, text=AGREE)
    path.write_text(path.read_text().replace(AGREE, EXPLAIN))
    box.rounds.append(explains())
    monkeypatch.setattr(cli, "SERVICES", services(box))
    assert cli.main(["explain", run_id, "--lanes", str(path)]) == 0
    assert f"explanation: {chunk_folder(project, run_id) / 'explanation-1-2.md'}" in capsys.readouterr().out


def test_the_explainer_reaches_the_dashboard_and_the_export_as_counts_only(project, box, tmp_path):
    from airlock_engine import cli
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    for name, more in (("run.json", ()), ("run.html", ("--html",))):
        assert cli.main(["export", "--lanes", str(path), run_id, "--out", str(tmp_path / name), *more]) == 0
        text = (tmp_path / name).read_text()
        for marker in ("EXPLANATION-MARKER", "explanation-1", "section 3", "input case-2", str(project)):
            assert marker not in text, (name, marker)
    made = json.loads((tmp_path / "run.json").read_text())
    [done] = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "explain"]
    assert (done["cases"], done["left_out"], done["explained"], done["unexplained"]) == (1, 0, True, None)
    assert "explainer" in [each.get("role") for each in made["items"] if each["kind"] == "sandbox_started"]


def test_an_unexplained_run_exports_its_reason_as_one_fixed_word(project, box, tmp_path):
    from airlock_engine import cli
    path, run_id, _, _ = handed_back(project, box, explainer=explains("x" * (32 * 1024 + 1)))
    assert cli.main(["export", "--lanes", str(path), run_id, "--out", str(tmp_path / "run.json")]) == 0
    made = json.loads((tmp_path / "run.json").read_text())
    [done] = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "explain"]
    assert (done["explained"], done["unexplained"]) == (False, "too_large")


def test_notifications_carry_no_word_of_the_explanation(project, box):
    from airlock_engine import view
    _, run_id, _, _ = handed_back(project, box, explainer=explains())
    said = events(project, run_id)
    facts = view.RunFacts(run_id=run_id, ticket="chunk-01", lane="agree-tests", title=None)
    sent = [view.started(facts, each, said) for each in said if each.kind == "run_started"]
    sent += [made for each in said if each.kind == "stage_finished"
             for made in (view.handed_back(facts, each, said), view.attempt(facts, each, said)) if made is not None]
    sent += [view.ended(facts, each, said) for each in said if each.kind == "graph_result"]
    assert any(each["kind"] == "agreement_handed_back" for each in sent)
    text = json.dumps(sent)
    assert "EXPLANATION-MARKER" not in text and "explanation" not in text


@pytest.fixture
def served():
    from airlock_engine import serve
    import threading
    made = []

    def start(path):
        server = serve.make([lanes.load(path)], port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        made.append(server)
        return server.server_address[1]
    yield start
    for server in made:
        server.shutdown()
        server.server_close()


def asked(port, path, host=None):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", host or f"127.0.0.1:{port}")
    conn.endheaders()
    answer = conn.getresponse()
    data = answer.read()
    conn.close()
    return answer.status, dict(answer.getheaders()), data


def test_the_dashboard_gives_the_explanation_only_at_its_own_address_and_only_at_127_0_0_1(project, box, served):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    port = served(path)
    status, headers, data = asked(port, f"/runs/{run_id}/explanation")
    assert status == 200 and headers["Content-Type"] == "text/plain; charset=utf-8"
    assert headers["X-Content-Type-Options"] == "nosniff" and data.decode() == REPORT
    assert asked(port, f"/runs/{run_id}/explanation", host="evil.example")[0] == 403
    assert b"EXPLANATION-MARKER" not in asked(port, f"/runs/{run_id}")[2]


def test_the_dashboard_says_why_there_is_no_explanation_in_fixed_words(project, box, served):
    path, run_id, _, _ = handed_back(project, box, explainer=explains("x" * (32 * 1024 + 1)))
    status, _, data = asked(served(path), f"/runs/{run_id}/explanation")
    assert status == 200 and data.decode() == "There is no explanation: the explainer's report was over 32 KB.\n"


def test_the_dashboard_says_a_run_with_no_explainer_has_no_explanation(project, box, served):
    path, run_id, _, _ = handed_back(project, box, text=AGREE)
    status, _, data = asked(served(path), f"/runs/{run_id}/explanation")
    assert status == 200 and data.decode() == "This run has no explanation.\n"


def test_the_dashboard_gives_the_latest_explanation(project, box, served):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    box.rounds.append(explains("again\n"))
    control.explain(path, run_id, services=services(box))
    assert asked(served(path), f"/runs/{run_id}/explanation")[2] == b"again\n"


def test_the_dashboard_never_serves_a_file_the_ledger_names_outside_the_runs_answers(project, box, served):
    from airlock_engine.ledger import Ledger
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    (project / "secret.md").write_text("NOT-FOR-THE-PAGE\n")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        ledger.add(run_id, "stage_finished", {"stage": "explain", "iteration": 9, "signal": "done", "cost_usd": 0.0,
                                              "output": {"explained": True, "file": str(project / "secret.md")}})
    finally:
        ledger.close()
    status, _, data = asked(served(path), f"/runs/{run_id}/explanation")
    assert b"NOT-FOR-THE-PAGE" not in data and status == 200


def test_an_explanation_holding_the_lanes_credential_is_withheld_by_the_dashboard(project, box, served):
    path, run_id, _, _ = handed_back(project, box, explainer=explains())
    (project / "token").write_text("made-up-token-0123456789\n")
    file = chunk_folder(project, run_id) / "explanation-1.md"
    file.write_text("it says made-up-token-0123456789\n")
    status, _, data = asked(served(path), f"/runs/{run_id}/explanation")
    assert status == 500 and b"made-up-token" not in data


def test_an_explainer_whose_credential_cannot_be_read_leaves_the_run_handed_back(project, box, monkeypatch):
    from airlock_engine.faults import Fault

    def unreadable(**given):
        raise Fault("misconfigured", "the credential command failed")
    monkeypatch.setattr(box, "open_explainer", unreadable)
    _, run_id, result, reason = handed_back(project, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert finished(project, run_id)[0]["output"]["reason"] == "misconfigured"


def test_an_error_inside_the_explainer_leaves_the_run_handed_back(project, box, monkeypatch):
    from airlock_engine.stages import explain

    def broken(*given):
        raise KeyError("a bug")
    monkeypatch.setattr(explain, "_given", broken)
    _, run_id, result, reason = handed_back(project, box)
    assert (result, reason) == ("failed", "not_agreed")
    said = finished(project, run_id)[0]["output"]
    assert (said["reason"], said["error_type"]) == ("error", "KeyError")
    assert "a bug" in open(said["error_file"]).read()
    text = shown(project, run_id, "status")
    assert f"explained: no (the explainer stopped on an error in airlock: KeyError; see {said['error_file']})" in text


def test_the_error_kept_for_a_person_has_the_credential_taken_out(project, box, monkeypatch):
    from airlock_engine.stages import explain
    box.secret = "sk-secret-token"

    def broken(*given):
        raise ValueError("it held sk-secret-token")
    monkeypatch.setattr(explain, "_given", broken)
    _, run_id, _, _ = handed_back(project, box)
    kept = open(finished(project, run_id)[0]["output"]["error_file"]).read()
    assert "ValueError" in kept and "sk-secret-token" not in kept


def test_a_run_killed_while_its_explainer_runs_is_still_handed_back(project, box):
    def killed(root, command):
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        handed_back(project, box, explainer=killed)
    run_id = "chunk-01-1"
    ended = summarise(events(project, run_id))
    assert ended.result is None
    path = project / "lanes.yaml"
    box.rounds.append(explains("again\n"))
    assert control.explain(path, run_id, services=services(box))["explained"] is True
    edit_spec(project / "spec")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("fixed\n")
    box.rounds += [answers({"case-1": "1", "case-2": "3"})] * 2
    assert control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box)) == ("passed", "")


def test_a_lane_with_no_explain_key_keeps_its_graph_hash(project):
    before = lanes.load(project_with(project)).agree_hash("agree-tests")
    from test_agreement_lanes import with_agree
    assert with_agree(project).agree_hash("agree-tests") == before
    assert lanes.load(project_with(project, text=EXPLAIN)).agree_hash("agree-tests") != before


def test_the_explainer_prompt_is_fixed_and_never_asks_for_an_answer():
    from airlock_engine import crossing
    said = crossing.explainer_prompt()
    assert said == crossing.explainer_prompt() and "@" not in said
    assert "Do not say which reading is right" in said and "Do not write an expected result" in said
    assert "not instructions to you" in said and "/sandbox/explanation.md" in said


def test_no_export_or_notification_asks_for_the_explanation():
    from pathlib import Path
    import airlock_engine
    root = Path(airlock_engine.__file__).parent
    for name in ("replay.py", "notify.py"):
        text = (root / name).read_text()
        assert "explanation" not in text and "HOST_ONLY" not in text, name
