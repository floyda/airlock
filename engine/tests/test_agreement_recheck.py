"""After a spec edit, an agreement lane with `recheck` asks one checker which of a chunk's cases the change could
alter, agrees only those again, and carries every other agreed answer onto the new spec. Every way the check can
fail reads the whole chunk, as a lane without `recheck` does."""
import json

import pytest
from airlock_engine import agreement, checks, control, forge, lanes, report
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from airlock_engine.stages import implement, recheck
from airlock_sandbox.session import Ran
from engine_helpers import FakeSandboxes, answers, edit_spec, git, says, spec_checkout
from test_agreement_scenarios import (
    AGREED,
    SCENARIOS,
    events,
    finished,
    project_with,
    written,
)

# These tests are about what the checker carries; the sample that checks it is tested in test_recheck_sample.py.
RECHECK = SCENARIOS.replace("      readers:", "      recheck: {model: claude-sonnet-5-5, usd: 0.30, sample: 0}\n      readers:")
SAMPLED = SCENARIOS.replace("      readers:", "      recheck: {model: claude-sonnet-5-5, usd: 0.30}\n      readers:")
CHANGED = {"case-2.json": '{"exit": 0, "stdout": {"n": 2}}'}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def run(path, box, chunk="chunk-01", **given):
    return control.start(path, "agree-tests", chunk, services=Services(sandboxes=box, forge=forge.Local()), **given)


def change_parts(root, folder="change"):
    return [path.read_text() for path in sorted((root / folder).glob("part-*.diff"))]


def shown(text: str) -> bytes:
    """The line a worker prints when a tool call has shown it this text."""
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t-1", "content": [{"type": "text", "text": text}]}]}}).encode() + b"\n"


def checker(listed, *, raw: bytes | None = None, cost=0.05, reads=lambda part: part, **said):
    """The checker's round: it reads the change part by part, `reads` saying what it is shown of each, writes its list
    to /sandbox/touched.json, then prints what a worker does."""
    def act(root, command):
        data = raw if raw is not None else json.dumps(listed).encode()
        if data != b"":
            (root / "touched.json").write_bytes(data)
        act.saw = {"change": "".join(change_parts(root)), "cases": sorted(p.name for p in (root / "cases").iterdir()),
                   "spec": sorted(p.name for p in (root / "spec").iterdir()), "prompt": "\n".join(command)}
        lines = says(cost=cost, **said)
        read = [shown(reads(part)) for folder in ("change", "format-change") for part in change_parts(root, folder)]
        return [*lines[:-1], *read, lines[-1]], Ran(0, b"", b"")
    return act


def agreed_then_edited(project, box, *, text=RECHECK, commit_edit=True):
    """chunk-01 agreed on the spec as committed, then the spec edited (and the edit committed)."""
    path = project_with(project, text=text)
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(AGREED)]
    first, result, _ = run(path, box)
    assert result == "passed"
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    if commit_edit:
        git(project / "spec", "commit", "-q", "-am", "edit")
    return path, first


def agreed(project, run_id):
    return json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())


def test_a_stale_chunk_with_recheck_set_asks_the_checker_and_agrees_only_the_touched_cases_again(project, box):
    path, first = agreed_then_edited(project, box)
    check = checker(["case-2.json"])
    box.rounds += [check, answers(CHANGED), answers(CHANGED)]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    roles = [each["role"] for each in box.opened[2:]]
    assert roles == ["checker", "reader", "reader"]
    assert [each["cases"] for each in box.opened[3:]] == [["case-2.json"], ["case-2.json"]]
    said = agreed(project, run_id)
    assert said["answers"] == {"case-1.json": {"exit": 0, "stdout": {"n": 1}}, "case-2.json": {"exit": 0, "stdout": {"n": 2}}}
    assert said["spec_hash"] == implement.spec_hash(project / "spec") != agreed(project, first)["spec_hash"]


def test_a_carried_cases_scenario_is_written_again_with_the_new_spec_hash(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run(path, box)
    now = implement.spec_hash(project / "spec")
    held = written(project)
    assert len(held) == 2 and all(now in text for text in held.values())
    assert checks.spec_problems(lanes.load(path)) == []


def test_the_checker_is_handed_the_new_spec_the_change_and_the_case_inputs_and_no_answer(project, box):
    path, _ = agreed_then_edited(project, box)
    check = checker(["case-2.json"])
    box.rounds += [check, answers(CHANGED), answers(CHANGED)]
    run(path, box)
    opened = box.opened[2]
    assert opened["role"] == "checker" and opened["files"] == ["cases", "change", "spec"]
    assert check.saw["cases"] == ["case-1.json", "case-2.json"] and check.saw["spec"] == ["SPEC.md"]
    assert "+A job sent back to the queue keeps its place." in check.saw["change"]
    assert check.saw["change"].startswith("[part 1 of 1 begins]\n--- a/SPEC.md\n+++ b/SPEC.md\n")
    seen = "".join(p.read_text() for p in opened["root"].rglob("*") if p.is_file())
    for answer in ('"n": 1', "stdout"):
        assert answer not in seen
    assert "/sandbox/touched.json" in check.saw["prompt"]


def test_the_checker_is_given_one_more_turn_for_each_32_kb_of_cases_it_is_handed(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run(path, box)
    command = box.commands[2]
    handed = sum(p.stat().st_size for p in (project / "cases" / "chunk-01").iterdir())
    assert int(command[command.index("--max-turns") + 1]) == recheck.turns(handed) == 80   # small cases: as before
    assert recheck.turns(128 * 1024) == 84 and recheck.turns(384 * 1024) == 92


def test_the_checker_s_prompt_names_no_answer_and_says_to_list_a_case_when_unsure():
    from airlock_engine import crossing
    prompt = crossing.recheck_prompt()
    assert "/sandbox/change:" in prompt and "/sandbox/touched.json" in prompt
    assert "When you are not sure whether the change reaches a case, list it." in prompt
    assert "answer" not in prompt.replace("You do not work out any result", "")


@pytest.mark.parametrize("round_, reason", [
    (checker(None, raw=b""), "nothing_written"),
    (checker(None, raw=b"not json"), "not_a_list"),
    (checker(None, raw=b'{"case-2.json": true}'), "not_a_list"),
    (checker(["case-9.json"]), "unknown_case"),
])
def test_a_checker_that_fails_or_names_an_unknown_case_makes_the_whole_chunk_run(project, box, round_, reason):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [round_, answers(CHANGED | {"case-1.json": AGREED["case-1.json"]}),
                   answers(CHANGED | {"case-1.json": AGREED["case-1.json"]})]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["cases"] for each in box.opened[3:]] == [["case-1.json", "case-2.json"]] * 2
    checked, = finished(project, run_id, "recheck")
    assert (checked["signal"], checked["output"]["reason"]) == ("whole", reason)
    assert "carried" not in agreed(project, run_id)


def test_a_checker_whose_sandbox_cannot_start_makes_the_whole_chunk_run(project, box):
    path, _ = agreed_then_edited(project, box)
    box.fail_open = True
    run_id, result, _ = run(path, box)   # the readers cannot start either; the point is the check
    checked, = finished(project, run_id, "recheck")
    assert (checked["signal"], checked["output"]["reason"]) == ("whole", "sandbox_failed")
    started = [e.body["stage"] for e in events(project, run_id) if e.kind == "stage_started"]
    assert result != "passed" and started[:2] == ["recheck", "read-1"]


def test_a_run_with_no_recorded_spec_commit_runs_the_whole_chunk(project, box):
    # The spec edit is left uncommitted when the chunk is first agreed, so no commit is recorded.
    path = project_with(project, text=RECHECK)
    spec_checkout(project / "spec")
    edit_spec(project / "spec", "Uncommitted when agreed.")
    box.rounds += [answers(AGREED), answers(AGREED)]
    first, _, _ = run(path, box)
    assert agreed(project, first)["spec_commit"] is None
    edit_spec(project / "spec", "Another rule.")
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["reason"]) == ("passed", "whole", "no_commit")
    assert [each["role"] for each in box.opened[2:]] == ["reader", "reader"]


def test_a_spec_at_its_commit_that_is_not_what_the_readers_read_runs_the_whole_chunk(project, box, tmp_path):
    _, first = agreed_then_edited(project, box)
    record = agreed(project, first)
    with pytest.raises(recheck.Whole) as raised:
        recheck.old_spec(project / "spec", record["spec_commit"], tmp_path / "old", "sha256:" + "0" * 64)
    assert raised.value.reason == "commit_differs"
    with pytest.raises(recheck.Whole) as raised:
        recheck.old_spec(project / "spec", "f" * 40, tmp_path / "gone", record["spec_hash"])
    assert raised.value.reason == "commit_gone"
    recheck.old_spec(project / "spec", record["spec_commit"], tmp_path / "kept", record["spec_hash"])
    assert "keeps its place" not in (tmp_path / "kept" / "SPEC.md").read_text()


def test_a_change_between_64_kb_and_128_kb_is_given_to_the_checker(project, box):
    path, _ = agreed_then_edited(project, box)
    (project / "spec" / "BIG.md").write_text("a line of the specification\n" * 3000)
    box.rounds += [checker([])]
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"]) == ("passed", "touched")
    assert 64 * 1024 < checked["output"]["change_bytes"] < 128 * 1024


def test_a_change_over_128_kb_runs_the_whole_chunk(project, box):
    path, _ = agreed_then_edited(project, box)
    (project / "spec" / "BIG.md").write_text("a line of the specification\n" * 6000)
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["reason"]) == ("passed", "whole", "too_large")
    assert [each["role"] for each in box.opened[2:]] == ["reader", "reader"]


def test_run_with_whole_ignores_recheck(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box, whole=True)
    assert result == "passed" and finished(project, run_id, "recheck") == []
    assert [each["role"] for each in box.opened[2:]] == ["reader", "reader"]


def test_whole_is_refused_on_a_ticket_lane(project):
    with pytest.raises(control.CannotStart, match="--whole is for an agreement lane"):
        control.start(project / "lanes.yaml", "toy", "T-001", whole=True)


def test_the_ledger_records_the_carried_cases_and_the_check_that_carried_them(project, box):
    path, first = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, _, _ = run(path, box)
    said = agreed(project, run_id)["carried"]
    assert said["carried_ids"] == ["case-1.json"] and said["cases"] == 1 and said["from_run"] == first
    assert said["spec_hash_before"] == agreed(project, first)["spec_hash"] and said["checked_by"] == "claude-sonnet-5-5"
    assert said["change_hash"].startswith("sha256:")
    compared, = finished(project, run_id, "compare")
    assert compared["output"]["carried"] == 1 and compared["output"]["change_hash"] == said["change_hash"]
    checked, = finished(project, run_id, "recheck")
    assert checked["output"]["touched"] == 1 and checked["output"]["carried"] == 1
    assert checked["cost_usd"] == pytest.approx(0.05)
    # The ledger names no case: the list is kept in the run's folder.
    assert "case-1" not in json.dumps([e.body for e in events(project, run_id)])


def test_a_checker_that_lists_no_case_carries_every_answer_and_no_reader_starts(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker([])]
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["role"] for each in box.opened[2:]] == ["checker"]
    assert agreed(project, run_id)["answers"] == agreed(project, "chunk-01-1")["answers"]


def test_the_report_says_how_many_cases_were_read_again_and_carried_and_what_the_checker_cost(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, _, _ = run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "rechecked: 1 case listed and read again, 1 carried; checker $0.05" in text


def test_a_lane_without_recheck_runs_a_stale_chunk_whole_as_before(project, box):
    path, _ = agreed_then_edited(project, box, text=SCENARIOS)
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    assert result == "passed" and finished(project, run_id, "recheck") == []
    assert [each["role"] for each in box.opened[2:]] == ["reader", "reader"]
    assert agreement.graph(2, True, False) == agreement.graph(2, True, False, False)


def test_a_chunk_agreed_on_the_spec_as_it_is_now_is_not_rechecked(project, box):
    path = project_with(project, text=RECHECK)
    spec_checkout(project / "spec")
    box.rounds += [answers(AGREED), answers(AGREED)] * 2
    run(path, box)
    run_id, result, _ = run(path, box)
    assert result == "passed" and finished(project, run_id, "recheck") == []


def test_check_says_a_stale_chunk_on_a_recheck_lane_will_be_checked_first(project, box):
    path, _ = agreed_then_edited(project, box)
    found = checks.spec_problems(lanes.load(path), "agree-tests")
    assert len(found) == 1 and "agree again: chunk-01" in found[0] and checks.RECHECKED in found[0]


def test_a_change_names_each_file_that_changed_and_a_file_that_is_not_text(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(), new.mkdir()
    (old / "SPEC.md").write_text("one\ntwo\n")
    (new / "SPEC.md").write_text("one\nthree\n")
    (old / "gone.md").write_text("gone\n")
    (new / "NEW.md").write_text("new\n")
    (new / "image.png").write_bytes(b"\xff\xfe\x00")
    made = recheck.change(old, new).decode()
    assert "--- /dev/null\n+++ b/NEW.md\n" in made and "--- a/gone.md\n+++ /dev/null\n" in made
    assert "-two\n+three\n" in made and "Binary file image.png changed\n" in made



def test_the_dashboard_is_given_the_checker_s_counts_and_never_a_case(project, box):
    from airlock_engine import view
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker(["case-2.json"]), answers(CHANGED), answers(CHANGED)]
    run_id, _, _ = run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        made = view.export(ledger.run(run_id), ledger.events(run_id), title=None, body=None, forge=None, graph=None)
    finally:
        ledger.close()
    checked, = [each for each in made["items"] if each["kind"] == "stage_finished" and each["stage"] == "recheck"]
    assert (checked["touched"], checked["carried"], checked["whole"], checked["signal"]) == (1, 1, None, "touched")
    assert "case-1" not in json.dumps(made) and "keeps its place" not in json.dumps(made)


def test_a_run_is_numbered_past_an_answers_folder_another_ledger_left(project, box):
    # The answers folder already holds chunk-01-1 and chunk-01-2, from a ledger that is not this one.
    path = project_with(project, text=RECHECK)
    for ident in ("chunk-01-1", "chunk-01-2"):
        (project / "answers" / "chunk-01" / ident).mkdir(parents=True)
    box.rounds += [answers(AGREED), answers(AGREED)]
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("chunk-01-3", "passed")


def test_list_says_which_commit_of_the_specification_each_chunk_was_last_agreed_on_and_no_answer(project, box):
    path = project_with(project, text=RECHECK, chunks=("chunk-01", "chunk-02", "chunk-03"))
    spec_checkout(project / "spec")
    first = git(project / "spec", "rev-parse", "HEAD")
    for chunk in ("chunk-01", "chunk-02"):
        box.rounds += [answers(AGREED), answers(AGREED)]
        assert run(path, box, chunk)[1] == "passed"
    assert f"  spec  agreed on commit {first[:12]}: 2 chunks (chunk-01, chunk-02)\n" in listed(path)
    edit_spec(project / "spec")
    git(project / "spec", "commit", "-q", "-am", "edit")
    second = git(project / "spec", "rev-parse", "HEAD")
    box.rounds += [checker([])]
    assert run(path, box, "chunk-02")[1] == "passed"
    said = [line for line in listed(path).splitlines() if line.startswith("  spec")]
    assert said == [f"  spec  agreed on commit {first[:12]}: 1 chunk (chunk-01)",
                    f"  spec  agreed on commit {second[:12]}: 1 chunk (chunk-02)"]


def test_list_says_so_when_a_chunk_was_agreed_on_a_specification_in_no_commit(project, box):
    path = project_with(project, text=RECHECK, chunks=("chunk-01",))
    assert "  spec" not in listed(path)   # never agreed
    box.rounds += [answers(AGREED), answers(AGREED)]
    assert run(path, box, "chunk-01")[1] == "passed"
    assert "  spec  agreed on files that were in no commit: 1 chunk (chunk-01)\n" in listed(path)


def listed(path) -> str:
    ledger = Ledger(path.parent / ".airlock" / "ledger.db") if (path.parent / ".airlock").is_dir() else None
    try:
        return report.list_text(lanes.load(path), ledger)
    finally:
        if ledger is not None:
            ledger.close()


def test_a_change_is_cut_into_parts_of_12_kb_that_say_which_they_are_and_lose_nothing():
    made = "".join(f"+Rule {n}: {'word ' * 40}ends.\n" for n in range(200)).encode()
    cut = recheck.parts(made)
    assert len(cut) > 3 and all(len(part.encode()) <= recheck.PART_BYTES + 100 for part in cut)
    assert cut[1].startswith(f"[part 2 of {len(cut)} begins]\n") and cut[1].endswith(f"[part 2 of {len(cut)} ends]\n")
    assert "".join("".join(part.splitlines(keepends=True)[1:-1]) for part in cut).encode() == made


def test_a_line_too_long_to_be_shown_whole_goes_on_in_the_next_after_the_same_mark():
    words = " ".join(f"word{n}" for n in range(600))
    lines = recheck.parts(f"-{words}\n+{'x' * 2500}\n".encode())[0].splitlines()[1:-1]
    assert all(len(line) <= recheck.LINE_CHARS for line in lines)
    taken = [line for line in lines if line[0] == "-"]
    assert taken[0] + "".join(line.removeprefix("-~ ") for line in taken[1:]) == "-" + words
    assert [line[:3] for line in lines if line[0] == "+"] == ["+xx", "+~ ", "+~ "]


def test_a_checker_that_did_not_read_the_whole_change_is_run_once_more_and_its_second_list_is_used(project, box):
    path, _ = agreed_then_edited(project, box)
    box.rounds += [checker([], reads=lambda part: part.replace("keeps its place", "...")), checker(["case-2.json"]),
                   answers(CHANGED), answers(CHANGED)]
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["touched"]) == ("passed", "touched", 1)
    assert [each["role"] for each in box.opened[2:]] == ["checker", "checker", "reader", "reader"]
    assert checked["output"]["cost_usd"] == pytest.approx(0.10)   # what both spent


def test_a_checker_that_twice_did_not_read_the_whole_change_makes_the_whole_chunk_run(project, box):
    path, _ = agreed_then_edited(project, box)
    half = checker([], reads=lambda part: part[:60])
    everything = CHANGED | {"case-1.json": AGREED["case-1.json"]}
    box.rounds += [half, half, answers(everything), answers(everything)]
    run_id, result, _ = run(path, box)
    checked, = finished(project, run_id, "recheck")
    assert (result, checked["signal"], checked["output"]["reason"]) == ("passed", "whole", "change_unread")
    assert [each["cases"] for each in box.opened[4:]] == [["case-1.json", "case-2.json"]] * 2


def test_the_checker_is_told_to_read_every_part_and_to_follow_each_case_to_its_end():
    from airlock_engine import crossing
    prompt = crossing.recheck_prompt()
    assert "Read every part of the change whole, one part in each call" in prompt
    assert "from its first step to its last" in prompt
