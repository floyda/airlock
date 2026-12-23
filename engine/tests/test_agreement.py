"""An agreement lane's run: readers side by side, then a comparison on the host. Agreed answers are written to the host;
a disagreement hands the run back with a report there. Nothing reaches a forge."""
import json
import threading

import pytest

from airlock_engine import control, forge
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from engine_helpers import FakeSandboxes, answers, crashes, says
from test_agreement_lanes import AGREE, with_agree

MARKER = "READER-ONE-MARKER-c41d"


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def project_with(project, *, chunks=("chunk-01",), text: str = AGREE):
    with_agree(project, text)
    (project / "cases" / "answer.schema.json").write_text("{}")   # any JSON value is in this format
    for chunk in chunks:
        (project / "cases" / chunk).mkdir(exist_ok=True)
        for name in ("case-1", "case-2"):
            (project / "cases" / chunk / name).write_text(f"input {name}\n")
    return project / "lanes.yaml"


def run(path, box, chunk=None):
    return control.start(path, "agree-tests", chunk, services=Services(sandboxes=box, forge=forge.Local()))


def answered(project, chunk: str, run_id: str) -> dict:
    return json.loads((project / "answers" / chunk / run_id / "agreed.json").read_text())


def events(project, run_id: str):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return ledger.events(run_id)
    finally:
        ledger.close()


def test_two_readers_that_give_the_same_answers_pass_the_run_and_write_the_answers_with_the_spec_record(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": '{"n": 1}', "case-2": "2"}),
                   answers({"case-1": '{ "n": 1.0 }', "case-2": "2"})]
    run_id, result, reason = run(path, box)
    assert (run_id, result, reason) == ("chunk-01-1", "passed", "")
    said = answered(project, "chunk-01", run_id)
    assert said["answers"] == {"case-1": {"n": 1}, "case-2": 2}
    assert said["chunk"] == "chunk-01" and said["run"] == run_id and said["round"] == 1
    assert said["models"] == ["claude-sonnet-5-5", "claude-opus-5-5"]
    assert said["spec_hash"].startswith("sha256:") and "spec_commit" in said and said["chunk_hash"].startswith("sha256:")
    assert (project / "answers" / "chunk-01" / "latest").read_text() == run_id + "\n"
    assert [each["role"] for each in box.opened] == ["reader", "reader"] and box.alive == set()


def test_readers_that_differ_on_a_case_hand_the_run_back_with_a_report_and_no_answers(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    folder = project / "answers" / "chunk-01" / run_id
    assert sorted(p.name for p in folder.iterdir()) == ["disagreements-1.json"]
    report = json.loads((folder / "disagreements-1.json").read_text())
    assert report["round"] == 1 and report["undecided"] == 0 and report["cases"] == 2
    (only,) = report["disagreed"]
    assert only["case"] == "case-2"
    assert only["readers"] == [{"reader": 1, "model": "claude-sonnet-5-5", "answer": 2},
                               {"reader": 2, "model": "claude-opus-5-5", "answer": 3}]
    assert not (project / "answers" / "chunk-01" / "latest").exists()
    compared = [e.body for e in events(project, run_id) if e.kind == "stage_finished" and e.body["stage"] == "compare"]
    assert compared[0]["output"] == {"round": 1, "cases": 2, "disagreed": 1, "undecided": 0,
                                     "report": str(folder / "disagreements-1.json"), "answers": None}


def test_the_ledger_of_an_agreement_run_holds_no_case_id_input_or_answer(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": f'"{MARKER}"', "case-2": "2"}), answers({"case-1": '"other"', "case-2": "2"})]
    run_id, _, _ = run(path, box)
    text = json.dumps([event.body for event in events(project, run_id)])
    for word in (MARKER, "case-1", "case-2", "input case", "other"):
        assert word not in text, word


def test_a_run_with_no_chunk_named_takes_the_one_chunk_never_agreed_alone_and_then_says_none_is_waiting(project, box):
    path = project_with(project, chunks=("chunk-01", "chunk-02"))
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    assert run(path, box, "chunk-01")[:2] == ("chunk-01-1", "passed")
    box.rounds += [answers({"case-1": "1", "case-2": "2"}), answers({"case-1": "1", "case-2": "3"})]
    assert run(path, box)[:2] == ("chunk-02-1", "failed")    # handed back: still waiting
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    assert run(path, box)[:2] == ("chunk-02-2", "passed")
    with pytest.raises(control.CannotStart) as caught:
        run(path, box)
    assert caught.value.code == "no_ticket_waiting"
    assert caught.value.problems == ["every chunk of lane agree-tests is agreed on the specification as it is now; "
                                     "name a chunk to agree it again"]


def test_a_chunk_that_is_not_there_cannot_be_named(project, box):
    with pytest.raises(control.CannotStart) as caught:
        run(project_with(project), box, "chunk-09")
    assert caught.value.code == "no_such_ticket"
    assert caught.value.problems == [f"there is no chunk chunk-09 in {project.resolve() / 'cases'}"]


def test_a_named_run_of_a_passed_chunk_writes_a_new_folder_and_leaves_the_earlier_answers_as_they_were(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    first, _, _ = run(path, box)
    before = (project / "answers" / "chunk-01" / first / "agreed.json").read_bytes()
    box.rounds += [answers({"case-1": "10", "case-2": "20"})] * 2
    second, result, _ = run(path, box, "chunk-01")
    assert (second, result) == ("chunk-01-2", "passed")
    assert (project / "answers" / "chunk-01" / first / "agreed.json").read_bytes() == before
    assert answered(project, "chunk-01", second)["answers"] == {"case-1": 10, "case-2": 20}
    assert (project / "answers" / "chunk-01" / "latest").read_text() == second + "\n"


def test_answers_already_written_for_a_run_are_never_written_over(project, box):
    path = project_with(project)
    (project / "answers" / "chunk-01" / "chunk-01-1").mkdir(parents=True)
    (project / "answers" / "chunk-01" / "chunk-01-1" / "agreed.json").write_text("kept")
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, result, _ = run(path, box)
    # The run is numbered past the folder that is there, before anything is spent.
    assert (run_id, result) == ("chunk-01-2", "passed")
    assert (project / "answers" / "chunk-01" / "chunk-01-1" / "agreed.json").read_text() == "kept"


def test_the_cost_limit_counts_every_reader(project, box):
    path = project_with(project, text=AGREE.replace("ticket_usd: 2.00", "ticket_usd: 0.50"))
    split = answers({"case-1": "1", "case-2": "3"}, cost=0.30)
    box.rounds += [answers({"case-1": "1", "case-2": "2"}, cost=0.30), split]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    assert summarise(events(project, run_id)).cost_usd == pytest.approx(0.60)
    (project.parent / "notes").mkdir()
    edited = project.parent / "notes" / "note.md"
    edited.write_text("A rule.")
    with pytest.raises(control.CannotStart, match="cost limit is spent: \\$0.60 of \\$0.50"):
        control.feedback(path, run_id, edited, services=Services(sandboxes=box, forge=forge.Local()))


def test_nothing_one_reader_wrote_reaches_the_next(project, box):
    path = project_with(project)
    box.rounds += [answers({"case-1": f'"{MARKER}"', "case-2": "2"}, text=MARKER),
                   answers({"case-1": '"x"', "case-2": "2"})]
    run(path, box)
    second = box.opened[1]["root"]
    for file in second.rglob("*"):
        if file.is_file():
            assert MARKER.encode() not in file.read_bytes(), file
    assert all(MARKER not in word for word in box.commands[1])
    assert sorted(p.name for p in (second / "answers").iterdir()) == ["case-1.json", "case-2.json"]


def once_edited(edit):
    """Two readers' rounds: the first makes the edit on the host while it reads; the second then crashes, and is
    started again on what the folder holds by then. The third round is that second start's."""
    done = threading.Event()

    def edits(root, command):
        edit()
        done.set()
        return answers({"case-1": "1", "case-2": "2"})(root, command)

    def crashes_after(root, command):
        assert done.wait(10)
        return crashes()(root, command)
    return [edits, crashes_after, answers({"case-1": "1", "case-2": "2"})]


def test_readers_given_different_specs_in_one_round_stop_the_run_and_write_nothing(project, box):
    path = project_with(project)
    box.rounds += once_edited(
        lambda: (project / "spec" / "SPEC.md").write_text("# changed while the readers read it\n"))
    _, result, reason = run(path, box)
    assert result == "stopped" and "the specification changed while the readers read it" in reason
    assert not (project / "answers" / "chunk-01").exists()


def test_a_case_a_reader_marks_undecided_hands_the_run_back_with_its_paragraph(project, box):
    path = project_with(project)
    words = "The specification does not say what happens at exactly two."
    box.rounds += [answers({"case-1": json.dumps({"undecided": words}), "case-2": "2"}),
                   answers({"case-1": "1", "case-2": "2"})]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    report = json.loads((project / "answers" / "chunk-01" / run_id / "disagreements-1.json").read_text())
    assert report["undecided"] == 1
    assert report["disagreed"][0]["readers"][0] == {"reader": 1, "model": "claude-sonnet-5-5", "undecided": words}


def test_an_answer_not_in_the_format_fails_that_case_for_that_reader(project, box):
    path = project_with(project)
    (project / "cases" / "answer.schema.json").write_text('{"type": "integer"}')
    box.rounds += [answers({"case-1": "1", "case-2": '"two"'}), answers({"case-1": "1", "case-2": '"two"'})]
    run_id, result, _ = run(path, box)
    report = json.loads((project / "answers" / "chunk-01" / run_id / "disagreements-1.json").read_text())
    assert result == "failed"
    assert [each["refused"] for each in report["disagreed"][0]["readers"]] == ["not_in_format", "not_in_format"]


def test_an_agreement_run_starts_no_forge_call(project, box):
    class NoForge(forge.Local):
        def __getattribute__(self, name):
            if name in ("clone", "push", "open_pr", "pr_state", "branch_tip", "read_file"):
                raise AssertionError(f"forge.{name} was called")
            return super().__getattribute__(name)

    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    assert control.start(path, "agree-tests", services=Services(sandboxes=box, forge=NoForge()))[1] == "passed"
    assert says   # the helpers' worker output is what each reader printed


def test_a_format_checker_that_cannot_run_stops_the_run_with_a_result_and_writes_nothing(project, box, monkeypatch):
    from airlock_engine import compare
    from airlock_engine.stages import compare_answers

    class Broken(compare.FormatChecker):
        def check(self, answer):
            raise RuntimeError("the format checker did not start")

    monkeypatch.setattr(compare_answers.compare, "FormatChecker", Broken)
    path = project_with(project)
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, result, reason = run(path, box)
    assert result == "stopped" and "the format checker could not run" in reason
    assert any(e.kind == "graph_result" for e in events(project, run_id))
    assert not (project / "answers" / "chunk-01" / run_id / "agreed.json").exists()


def test_a_format_checker_whose_child_ends_while_starting_says_it_did_not_start(monkeypatch):
    from airlock_engine import compare

    class Gone:
        def poll(self, seconds):
            return True

        def recv(self):
            raise EOFError

        def close(self):
            pass

    checker = compare.FormatChecker({})
    monkeypatch.setattr(checker._context, "Pipe", lambda: (Gone(), Gone()))
    monkeypatch.setattr(checker._context, "Process", lambda **given: type("P", (), {
        "start": lambda self: None, "is_alive": lambda self: False, "join": lambda self, t: None})())
    with pytest.raises(RuntimeError, match="did not start"):
        checker._start()


def test_readers_given_different_formats_in_one_round_stop_the_run_and_the_format_is_recorded(project, box):
    path = project_with(project)
    box.rounds += once_edited(
        lambda: (project / "cases" / "answer.schema.json").write_text('{"type": "integer"}'))
    _, result, reason = run(path, box)
    assert result == "stopped" and "the answer format changed while the readers read it" in reason
    box.rounds += [answers({"case-1": "1", "case-2": "2"})] * 2
    run_id, result, _ = run(path, box)
    assert result == "passed" and answered(project, "chunk-01", run_id)["format_hash"].startswith("sha256:")
