"""A pool: `airlock run --lane NAME` with no chunk named takes every chunk agreed on another specification, and every
chunk never agreed, as one run, so that each reader reads the specification once for all of them. Each chunk is
checked, compared, written and handed back on its own, as if it had had a run of its own (airlock-lab design note
2026-12-18-airlock-pooled-reading-design.md)."""
import json
import threading

import pytest
from airlock_engine import agreement, control, crossing, forge, lanes, report, summary
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import implement
from engine_helpers import FakeSandboxes, answers, edit_spec, git, spec_checkout
from test_agreement_explain import explains
from test_agreement_recheck import RECHECK, checker
from test_agreement_scenarios import AGREED, SCENARIOS, events, project_with, written

CHUNKS = ("chunk-01", "chunk-02", "chunk-03")
CHANGED = '{"exit": 0, "stdout": {"n": 2}}'


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def run(path, box, chunk=None, **given):
    return control.start(path, "agree-tests", chunk, services=services(box), **given)


def pooled(chunks, given=AGREED, changed=None):
    """One reader's answers for every case of the chunks, named <chunk>/<case id>, with any in `changed` instead."""
    made = {f"{chunk}/{case}": value for chunk in chunks for case, value in given.items()}
    return answers({**made, **(changed or {})})


SPLIT = {"chunk-02/case-2.json": CHANGED}   # the second reader differs on one case of chunk-02


def said(project, chunk, run_id):
    return json.loads((project / "answers" / chunk / run_id / "agreed.json").read_text())


def latest(project, chunk):
    return (project / "answers" / chunk / "latest").read_text().strip()


def one_agreed_then_edited(project, box, text=SCENARIOS, chunks=CHUNKS):
    """chunk-01 agreed by name on the spec as committed, then the spec edited and the edit committed: chunk-01 is
    stale, and the other chunks were never agreed."""
    path = project_with(project, text=text, chunks=chunks)
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(AGREED)]
    assert run(path, box, "chunk-01")[:2] == ("chunk-01-1", "passed")
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    return path


def started(project, run_id):
    return next(each.body for each in events(project, run_id) if each.kind == "run_started")


def compared(project, run_id):
    return [each.body for each in events(project, run_id)
            if each.kind == "stage_finished" and each.body["stage"] == "compare"][-1]


def test_a_run_with_no_chunk_named_takes_every_stale_and_every_never_agreed_chunk_as_one_run(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS)]
    run_id, result, reason = run(path, box)
    assert (run_id, result, reason) == ("pool-1", "passed", "")
    assert started(project, run_id)["chunks"] == list(CHUNKS) and started(project, run_id)["ticket"] == "pool"
    for each in box.opened[2:]:
        assert each["role"] == "reader" and each["cases"] == list(CHUNKS)


def test_naming_one_chunk_still_runs_that_chunk_alone(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box, "chunk-02")
    assert (run_id, result) == ("chunk-02-1", "passed")
    assert "chunks" not in started(project, run_id)
    assert box.opened[-1]["cases"] == ["case-1.json", "case-2.json"]   # no folder by chunk
    assert crossing.POOLED_FOR_READERS not in box.commands[-1][-1]


def test_one_chunk_waiting_runs_alone_as_itself(project, box):
    path = one_agreed_then_edited(project, box, chunks=("chunk-01",))
    box.rounds += [answers(AGREED), answers(AGREED)]
    assert run(path, box)[:2] == ("chunk-01-2", "passed")


def test_each_reader_reads_the_specification_once_for_every_chunk_in_the_pool(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS)]
    run(path, box)
    readers = box.opened[2:]
    assert len(readers) == 2 and all(each["spec"] == ["SPEC.md"] for each in readers)
    for each in readers:
        assert sorted(p.name for p in (each["root"] / "cases" / "chunk-02").iterdir()) == ["case-1.json", "case-2.json"]
    prompt = " ".join(box.commands[-1])
    assert crossing.POOLED_FOR_READERS in prompt
    assert crossing.reader_prompt(1, pooled=True).count("/sandbox/answers/<chunk>/<case id>.json") == 1


def test_each_chunk_s_agreed_answers_are_written_to_its_own_answers_folder_under_the_pool_s_run_id(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS)]
    run_id, _, _ = run(path, box)
    now = implement.spec_hash(project / "spec")
    for chunk in CHUNKS:
        record = said(project, chunk, run_id)
        assert record["chunk"] == chunk and record["run"] == run_id and record["spec_hash"] == now
        assert record["answers"] == {"case-1.json": {"exit": 0, "stdout": {"n": 1}},
                                     "case-2.json": {"exit": 2, "stdout": None}}
        assert latest(project, chunk) == run_id
    assert len(written(project)) == 6   # each chunk's scenarios, then the stubs check once
    assert agreement.waiting(lanes.load(path).agree["agree-tests"]) == []


def test_a_chunk_that_does_not_agree_is_handed_back_while_the_others_keep_their_agreed_answers(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT)]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert latest(project, "chunk-01") == latest(project, "chunk-03") == run_id
    assert not (project / "answers" / "chunk-02" / "latest").exists()
    assert sorted(p.name for p in (project / "answers" / "chunk-02" / run_id).iterdir()) == ["disagreements-1.json"]
    report_ = json.loads((project / "answers" / "chunk-02" / run_id / "disagreements-1.json").read_text())
    assert report_["chunk"] == "chunk-02" and [each["case"] for each in report_["disagreed"]] == ["case-2.json"]
    output = compared(project, run_id)["output"]
    assert {chunk: state["signal"] for chunk, state in output["chunks"].items()} == {
        "chunk-01": "agreed", "chunk-02": "not_agreed", "chunk-03": "agreed"}
    assert output["disagreed"] == 1 and output["cases"] == 6
    assert len(written(project)) == 4   # the chunks that agreed have their scenarios, though the pool was handed back
    assert agreement.waiting(lanes.load(path).agree["agree-tests"]) == ["chunk-02"]


def test_list_shows_each_chunk_s_latest_run_as_the_pool_s_id_and_its_own_state(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT)]
    run_id, _, _ = run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        lines = report.list_text(lanes.load(path), ledger).splitlines()
        shown = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    at = lines.index("agree-tests")
    assert lines[at + 1:at + 4] == [f"  chunk-01  passed ({run_id})", f"  chunk-02  failed ({run_id})",
                                    f"  chunk-03  passed ({run_id})"]
    assert "agreement: pool of 3 chunks, round 1: 6 cases, 1 disagreed, 0 undecided" in shown
    assert "chunk-01: agreed, 2 cases, 0 disagreed, 0 undecided" in shown
    assert "chunk-02: handed back, 2 cases, 1 disagreed, 0 undecided" in shown
    assert "case-2" not in shown


def test_each_chunk_is_checked_on_its_own_and_a_checker_is_handed_only_its_own_chunk_s_cases(project, box):
    path = project_with(project, text=RECHECK, chunks=CHUNKS[:2])
    spec_checkout(project / "spec")
    box.rounds += [pooled(CHUNKS[:2]), pooled(CHUNKS[:2])]
    assert run(path, box)[:2] == ("pool-1", "passed")
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    first, second = checker(["case-2.json"]), checker([])
    box.rounds += [first, second, answers({"chunk-01/case-2.json": CHANGED}), answers({"chunk-01/case-2.json": CHANGED})]
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("pool-2", "passed")
    assert [each["role"] for each in box.opened[2:]] == ["checker", "checker", "reader", "reader"]
    assert first.saw["cases"] == second.saw["cases"] == ["case-1.json", "case-2.json"]
    assert [each["cases"] for each in box.opened[4:]] == [["chunk-01"], ["chunk-01"]]
    assert sorted(p.name for p in (box.opened[4]["root"] / "cases" / "chunk-01").iterdir()) == ["case-2.json"]
    assert said(project, "chunk-01", run_id)["answers"]["case-2.json"] == {"exit": 0, "stdout": {"n": 2}}
    assert said(project, "chunk-02", run_id)["carried"]["cases"] == 2   # nothing touched: every answer carried
    assert sorted([each.body["stage"] for each in events(project, run_id) if each.kind == "stage_finished"][:2]) == [
        "recheck-1", "recheck-2"]


def test_each_checker_s_tokens_are_reported_on_its_own_line_and_spend_adds_a_pool_s_checkers_up(project, box):
    path = project_with(project, text=RECHECK, chunks=CHUNKS[:2])
    spec_checkout(project / "spec")
    box.rounds += [pooled(CHUNKS[:2]), pooled(CHUNKS[:2])]
    assert run(path, box)[:2] == ("pool-1", "passed")
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    met = threading.Barrier(2, timeout=10)   # both checkers are at work before either makes its call

    def beside(act):
        def waits(root, command):
            met.wait()
            return act(root, command)
        return waits
    box.rounds += [beside(checker([], read=31314, session="s-1", message="m-1")),
                   beside(checker([], read=33614, session="s-2", message="m-2"))]
    assert run(path, box)[:2] == ("pool-2", "passed")
    rows = {row.stage: row for row in summary.summarise(events(project, "pool-2")).rows}
    assert (rows["recheck-1"].cache_read, rows["recheck-2"].cache_read) == (31314, 33614)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        found = [each for each in report.breakdown(ledger) if each["stage"].startswith("recheck")]
    finally:
        ledger.close()
    assert [(each["stage"], each["sessions"]) for each in found] == [("recheck", 2)]


def test_a_chunk_the_checker_sends_whole_is_read_whole_inside_the_pool(project, box):
    path = project_with(project, text=RECHECK, chunks=CHUNKS[:2])
    spec_checkout(project / "spec")
    box.rounds += [pooled(CHUNKS[:2]), pooled(CHUNKS[:2])]
    run(path, box)
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    read = {"chunk-01/case-1.json": AGREED["case-1.json"], "chunk-01/case-2.json": AGREED["case-2.json"],
            "chunk-02/case-1.json": AGREED["case-1.json"]}
    box.rounds += [checker(None, raw=b"not json"), checker(["case-1.json"]), answers(read), answers(read)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    reader = box.opened[4]["root"] / "cases"
    assert sorted(p.name for p in (reader / "chunk-01").iterdir()) == ["case-1.json", "case-2.json"]
    assert sorted(p.name for p in (reader / "chunk-02").iterdir()) == ["case-1.json"]
    assert "carried" not in said(project, "chunk-01", run_id) and said(project, "chunk-02", run_id)["carried"]["cases"] == 1


def test_feedback_on_a_pool_starts_a_new_round_for_the_chunks_that_were_handed_back_only(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT)]
    run_id, result, _ = run(path, box)
    assert result == "failed"
    edit_spec(project / "spec", "Section 4 decides the second rule.")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("The second rule is now decided by section 4.\n")
    box.rounds += [answers({"chunk-02/case-1.json": AGREED["case-1.json"], "chunk-02/case-2.json": CHANGED})] * 2
    result, _ = control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert result == "passed"
    assert [each["cases"] for each in box.opened[-2:]] == [["chunk-02"], ["chunk-02"]]
    record = said(project, "chunk-02", run_id)
    assert record["round"] == 2 and record["answers"]["case-2.json"] == {"exit": 0, "stdout": {"n": 2}}
    assert said(project, "chunk-01", run_id)["round"] == 1   # agreed in round 1, and never written over


def test_feedback_starts_its_round_with_every_chunk_the_edit_made_stale_in_the_same_run(project, box):
    path = project_with(project, text=SCENARIOS, chunks=CHUNKS[:2])
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(AGREED)]
    assert run(path, box, "chunk-01")[1] == "passed"
    box.rounds += [answers(AGREED), answers({**AGREED, "case-2.json": CHANGED})]
    run_id, result, _ = run(path, box, "chunk-02")
    assert (run_id, result) == ("chunk-02-1", "failed")
    edit_spec(project / "spec", "Section 4 decides the second rule.")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("The second rule is now decided by section 4.\n")
    box.rounds += [pooled(CHUNKS[:2])] * 2
    result, _ = control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert result == "passed"
    assert [each["cases"] for each in box.opened[-2:]] == [["chunk-01", "chunk-02"]] * 2
    assert latest(project, "chunk-01") == latest(project, "chunk-02") == run_id
    given = [each.body for each in events(project, run_id) if each.kind == "feedback"][-1]
    assert given["chunks"] == ["chunk-01", "chunk-02"]


def test_a_pool_handed_back_explains_each_chunk_that_did_not_agree_beside_its_own_report(project, box):
    text = SCENARIOS.replace("readers: [", "explain: {model: claude-sonnet-5-5, usd: 0.50}\n      readers: [")
    path = one_agreed_then_edited(project, box, text=text)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT), explains()]
    run_id, result, _ = run(path, box)
    assert result == "failed"
    assert [each["role"] for each in box.opened[2:]] == ["reader", "reader", "explainer"]
    assert (project / "answers" / "chunk-02" / run_id / "explanation-1.md").is_file()
    assert not (project / "answers" / "chunk-01" / run_id / "explanation-1.md").exists()


def test_a_pool_whose_scenarios_fail_after_a_hand_back_is_still_explained_and_takes_feedback(project, box):
    text = SCENARIOS.replace("readers: [", "explain: {model: claude-sonnet-5-5, usd: 0.50}\n      readers: [")
    path = one_agreed_then_edited(project, box, text=text)
    before = written(project)
    no_rule = {"chunk-03/case-1.json": '{"exit": 7, "stdout": null}'}   # agreed, but no rule of the template fits
    box.rounds += [pooled(CHUNKS, changed=no_rule), pooled(CHUNKS, changed={**SPLIT, **no_rule}), explains()]
    run_id, result, reason = run(path, box)
    assert (result, reason.split(":")[0]) == ("failed", "scenarios_invalid")
    stages = [each.body["stage"] for each in events(project, run_id) if each.kind == "stage_started"]
    assert stages[-2:] == ["explain", "scenarios"]   # explained first, so a failed write cannot hide the hand-back
    assert (project / "answers" / "chunk-02" / run_id / "explanation-1.md").is_file()
    assert written(project) == before                 # the hidden tests are as they were
    edit_spec(project / "spec", "Section 4 decides the second rule.")
    (project.parent / "notes").mkdir(exist_ok=True)
    (project.parent / "notes" / "note.md").write_text("The second rule is now decided by section 4.\n")
    box.rounds += [answers({"chunk-02/case-1.json": AGREED["case-1.json"], "chunk-02/case-2.json": CHANGED})] * 2
    result, _ = control.feedback(path, run_id, project.parent / "notes" / "note.md", services=services(box))
    assert result == "passed"
    assert [each["cases"] for each in box.opened[-2:]] == [["chunk-02"], ["chunk-02"]]


def padded(project, kb: int):
    """Each chunk a little over 50 KB: one case of 50,000 bytes besides its two small ones."""
    text = SCENARIOS.replace("      readers:", f"      chunk_kb: {kb}\n      readers:")
    path = project_with(project, text=text, chunks=CHUNKS)
    for chunk in CHUNKS:
        (project / "cases" / chunk / "padding.json").write_text(json.dumps({"args": ["x" * 50000], "clause": "one"}))
    return path


def test_cases_over_the_lane_s_chunk_kb_are_split_into_as_few_pools_as_fit(project):
    lane = lanes.load(padded(project, 64)).agree["agree-tests"]
    assert agreement.pools(lane, list(CHUNKS)) == [("chunk-01",), ("chunk-02",), ("chunk-03",)]
    lane = lanes.load(padded(project, 128)).agree["agree-tests"]
    assert agreement.pools(lane, list(CHUNKS)) == [("chunk-01", "chunk-02"), ("chunk-03",)]
    lane = lanes.load(padded(project, 160)).agree["agree-tests"]
    assert agreement.pools(lane, list(CHUNKS)) == [CHUNKS]


def test_pools_too_large_for_one_run_are_run_one_after_another(project, box):
    path = padded(project, 128)
    full = {**AGREED, "padding.json": AGREED["case-1.json"]}
    box.rounds += [pooled(CHUNKS[:2], full), pooled(CHUNKS[:2], full), answers(full), answers(full)]
    made = []
    run_id, result, _ = run(path, box, on_run=made.append)
    assert made == ["pool-1", "chunk-03-1"] and (run_id, result) == ("chunk-03-1", "passed")
    assert [latest(project, chunk) for chunk in CHUNKS] == ["pool-1", "pool-1", "chunk-03-1"]


def test_a_run_with_every_chunk_agreed_on_the_spec_as_it_is_is_refused_and_names_how_to_agree_one_again(project, box):
    path = project_with(project, chunks=CHUNKS[:2])
    box.rounds += [pooled(CHUNKS[:2])] * 2
    assert run(path, box)[:2] == ("pool-1", "passed")
    with pytest.raises(control.CannotStart) as caught:
        run(path, box)
    assert caught.value.code == "no_ticket_waiting"


def test_the_ledger_of_a_pool_holds_no_case_id_input_or_answer(project, box):
    path = one_agreed_then_edited(project, box)
    box.rounds += [pooled(CHUNKS), pooled(CHUNKS, changed=SPLIT)]
    run_id, _, _ = run(path, box)
    text = json.dumps([event.body for event in events(project, run_id)])
    for word in ("case-1", "case-2", '"n": 2', "stdout"):
        assert word not in text, word


def test_a_stopped_pool_says_to_run_the_lane_again_not_a_chunk(project, box, monkeypatch):
    """When it cannot be resumed: here, as an older airlock left it, with no word of what its readers were given."""
    path = one_agreed_then_edited(project, box)
    monkeypatch.setattr(agreement, "_inputs", lambda lane, chunks: {})
    box.fail_open = True
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("pool-1", "stopped")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.status_text(ledger.run(run_id), ledger.events(run_id), running=False)
    finally:
        ledger.close()
    assert "Then: airlock run --lane agree-tests" in text and "agree-tests pool" not in text


def test_a_pool_s_readers_are_told_one_fixed_sentence_more_and_nothing_else():
    one, many = crossing.reader_prompt(1), crossing.reader_prompt(1, pooled=True)
    assert many == one.rstrip("\n") + "\n\n" + crossing.POOLED_FOR_READERS + "\n"
    assert crossing.reader_prompt(2, pooled=True).startswith(crossing.SPEC_CHANGED_FOR_READERS)
    assert crossing.reader_prompt(1) == crossing.reader_prompt(1, pooled=False)
