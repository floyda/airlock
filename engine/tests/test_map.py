"""The map of marks: after a change to the rules, the product plays the older tests in sandboxes, and only those that
ran a marked function, or that it cannot speak for, go to the checkers. The others keep their answers, a sample of them
is read again, and whenever the map cannot be used every older test is checked, as without one."""
import json

import pytest
from airlock_engine import checks, control, forge, lanes, maps, marks, report, view
from airlock_engine.context import Services
from airlock_engine.stages import recheck
from airlock_sandbox.launcher import BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import Ran
from engine_helpers import FakeSandboxes, edit_spec, git, says, spec_checkout
from test_agreement_recheck import SAMPLED, checker
from test_agreement_scenarios import events, finished, project_with

CHUNKS = ("chunk-01", "chunk-02")
CASES = [f"case-{n}.json" for n in range(1, 7)]
PLACE = "moments:wageOf"
LANE = SAMPLED.replace("usd: 0.30}", "usd: 0.30, sample: 0.10}")


@pytest.fixture
def box(tmp_path):
    made = FakeSandboxes(tmp_path / "sandboxes")
    made.functions = [PLACE, "moments:other"]
    made.plays = lambda ident: {"ran": [PLACE] if ident.endswith(("case-2", "case-3")) else []}
    return made


@pytest.fixture(autouse=True)
def few_is_enough(monkeypatch):
    monkeypatch.setattr(maps, "MANY", 2)


def run(path, box, chunk=None, **given):
    return control.start(path, "agree-tests", chunk, services=Services(sandboxes=box, forge=forge.Local()), **given)


def reads(changed=None, saw=None):
    """A reader that answers every case it is handed by its number, save those in `changed`, named <chunk>/<case>."""
    def act(root, command):
        for case in sorted(p for p in (root / "cases").rglob("*") if p.is_file()):
            name = str(case.relative_to(root / "cases"))
            if saw is not None:
                saw.append(name)
            n = int(case.stem.split("-")[-1])
            kept = root / "answers" / f"{name}.json"
            kept.parent.mkdir(parents=True, exist_ok=True)
            kept.write_text(json.dumps((changed or {}).get(name, {"exit": 0, "stdout": {"n": n}})))
        return says(), Ran(0, b"", b"")
    return act


def checks_pack(*wanted, saw=None):
    """A checker that lists the files of its pack whose names end so."""
    def act(root, command):
        handed = sorted(p.name for p in (root / "cases").iterdir())
        if saw is not None:
            saw.append({"cases": handed, "files": sorted(p.name for p in root.iterdir()), "prompt": "\n".join(command)})
        return checker([each for each in handed if each.endswith(wanted)] if wanted else [])(root, command)
    return act


def marked(project, *, places=(PLACE,), refused=False, leave_out=0, name=marks.FILE):
    """Marks for every edit between the first commit of the rules and the rules as they are."""
    now = {"SPEC.md": (project / "spec" / "SPEC.md").read_bytes()}
    first = git(project / "spec", "rev-list", "--max-parents=0", "HEAD").split()[0]
    before = {"SPEC.md": git(project / "spec", "show", f"{first}:./SPEC.md").encode() + b"\n"}
    edits = marks.edits(before, now)[leave_out:]
    (project / name).write_text(json.dumps({"refused_inputs": refused, "edits": [
        {"edit": each.name, "places": list(places), "why": "the rule of the wage"} for each in edits]}))


def agreed_then_edited(project, box, *, chunks=CHUNKS, text=LANE, mark=True, **said):
    path = project_with(project, text=text, chunks=chunks)
    for chunk in chunks:
        for n in range(1, 7):
            (project / "cases" / chunk / f"case-{n}.json").write_text(json.dumps({"args": [str(n)], "clause": "one"}))
    spec_checkout(project / "spec")
    box.rounds += [reads(), reads()]
    assert run(path, box)[1] == "passed"
    edit_spec(project / "spec", "A job sent back to the queue keeps its place.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    if mark:
        marked(project, **said)
    box.before = len(box.opened)
    return path


def mapped(project, run_id):
    each, = finished(project, run_id, "map")
    return each["signal"], each["output"]


def kinds(project, run_id, kind):
    return [each.body for each in events(project, run_id) if each.kind == kind]


def roles(box):
    return [each["role"] for each in box.opened[box.before:]]


NEW = {"exit": 0, "stdout": {"n": 99}}


# A run that goes by the map

def test_only_the_tests_that_ran_a_marked_function_go_to_a_checker_and_the_rest_keep_their_answers(project, box):
    path = agreed_then_edited(project, box)
    saw, handed = [], []
    changed = {"chunk-01/case-2.json": NEW, "chunk-02/case-2.json": NEW}
    box.rounds += [checks_pack("case-2.json", saw=saw), reads(changed, handed), reads(changed)]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("passed", "")
    signal, said = mapped(project, run_id)
    assert signal == "picked"
    assert {key: said[key] for key in ("older", "picked", "left", "packs", "ran", "edits", "places", "lane")} == {
        "older": 12, "picked": 4, "left": 8, "packs": 1, "ran": 4, "edits": 1, "places": 1, "lane": "toy"}
    assert roles(box) == ["checker", "reader", "reader"]
    assert saw[0]["cases"] == ["001-case-2.json", "002-case-3.json", "003-case-2.json", "004-case-3.json"]
    # Of each chunk: the one listed, one of what was picked and not listed, and one of what the map left out.
    assert len(handed) == 6 and {"chunk-01/case-2.json", "chunk-01/case-3.json"} < set(handed)
    for chunk in CHUNKS:
        record = json.loads((project / "answers" / chunk / run_id / "agreed.json").read_text())
        assert record["answers"]["case-2.json"] == NEW and record["answers"]["case-5.json"]["stdout"] == {"n": 5}
        assert record["sample"]["sampled"] == 2 and len(record["carried"]["map"]["ids"]) == 3
        assert record["carried"]["map"]["marks"] == said["marks"]


def test_a_run_of_one_chunk_goes_by_the_map_too(project, box):
    path = agreed_then_edited(project, box, chunks=("chunk-01",))
    box.rounds += [checks_pack("case-2.json"), reads({"case-2.json": NEW}), reads({"case-2.json": NEW})]
    run_id, result, _ = run(path, box, "chunk-01")
    assert result == "passed" and mapped(project, run_id)[0] == "picked"
    said = finished(project, run_id, "recheck")[0]["output"]
    assert (said["cases"], said["touched"], said["left"], said["sampled"], said["sampled_left"], said["carried"]) \
        == (6, 1, 4, 2, 1, 3)


def test_a_test_the_product_cannot_speak_for_is_picked(project, box):
    path = agreed_then_edited(project, box, chunks=("chunk-01",), refused=True)
    box.plays = lambda ident: {"chunk-01-case-1": {"result": "fail"}, "chunk-01-case-4": {"ran": None},
                               "chunk-01-case-5": {"refused": True}}.get(ident, {})
    written = [p for p in (project / "holdouts" / "scenarios").iterdir() if "case-6" in p.name]
    assert len(written) == 1
    written[0].unlink()   # that case has no hidden test
    box.rounds += [checks_pack(), reads(), reads()]
    run_id, *_ = run(path, box)
    _, said = mapped(project, run_id)
    assert {key: said[key] for key in ("picked", "ran", "not_passed", "untraced", "refused")} == {
        "picked": 4, "ran": 0, "not_passed": 2, "untraced": 1, "refused": 1}


def test_a_refused_input_is_left_out_when_the_marks_say_the_change_lets_none_in(project, box):
    path = agreed_then_edited(project, box, chunks=("chunk-01",))
    box.plays = lambda ident: {"refused": True}
    box.rounds += [reads(), reads()]
    run_id, result, _ = run(path, box)
    assert result == "passed" and mapped(project, run_id)[1]["picked"] == 0
    assert roles(box) == ["reader", "reader"]   # nothing picked: no checker, and the sample all the same


def test_a_checker_and_a_reader_are_told_nothing_of_the_map(project, box):
    path = agreed_then_edited(project, box)
    saw = []
    box.rounds += [checks_pack(saw=saw), reads(), reads()]
    run(path, box)
    assert saw[0]["files"] == ["cases", "change", "spec"]
    for opened in box.opened[box.before:]:
        text = "".join(p.read_text() for p in opened["root"].rglob("*") if p.is_file())
        assert PLACE not in text and "marks" not in text
    for command in box.commands[-3:]:
        assert PLACE not in " ".join(command) and " map " not in " ".join(command)


def test_the_product_is_played_only_in_sandboxes_and_from_a_bundle(project, box):
    path = agreed_then_edited(project, box)
    box.rounds += [checks_pack(), reads(), reads()]
    run_id, *_ = run(path, box)
    asked, = box.traced
    assert asked["bundle"] and asked["places"] == [PLACE] and len(asked["tests"]) == 12 == len(asked["trial"])
    assert box.validated == []
    folder = project / ".airlock" / "runs" / run_id
    assert not list(folder.rglob("clone.git"))


def test_a_pack_holds_at_most_so_many_tests_and_the_tests_of_a_pack_with_no_list_are_all_read(project, box, monkeypatch):
    monkeypatch.setattr(maps, "PACK", 3)
    path = agreed_then_edited(project, box)
    handed = []
    box.rounds += [checker(None, raw=b"not json"), checker(None, raw=b"not json"), reads(saw=handed), reads()]
    run_id, result, _ = run(path, box)
    assert result == "passed" and mapped(project, run_id)[1]["packs"] == 2
    assert [finished(project, run_id, f"pack-{n}")[0]["signal"] for n in (1, 2)] == ["whole", "whole"]
    assert {f"{chunk}/case-{n}.json" for chunk in CHUNKS for n in (2, 3)} < set(handed)


def test_tests_agreed_on_different_older_rules_are_never_in_one_pack(project, box):
    path = agreed_then_edited(project, box)
    box.rounds += [checks_pack(), reads(), reads()]
    assert run(path, box, "chunk-01")[1] == "passed"   # chunk-02 stays on the rules before
    edit_spec(project / "spec", "A job has a name.")
    git(project / "spec", "commit", "-q", "-am", "again")
    marked(project)   # one passage since the first rules, and another since the second
    found = json.loads((project / marks.FILE).read_text())
    config = lanes.load(path)
    given = config.agree["agree-tests"].agree
    records = {chunk: recheck.agreed(given.answers, chunk) for chunk in CHUNKS}
    every = maps.every(maps.edits(given, records))
    assert len(every) == 2
    found["edits"] = [{"edit": each.name, "places": [PLACE], "why": "x"} for each in every]
    (project / marks.FILE).write_text(json.dumps(found))
    box.rounds += [checks_pack(), checks_pack(), reads(), reads()]
    run_id, *_ = run(path, box)
    assert mapped(project, run_id)[1]["packs"] == 2


# The sample

def test_a_differing_test_that_the_map_left_out_agrees_no_chunk_by_the_map_and_runs_again_without_it(project, box):
    path = agreed_then_edited(project, box)
    every = {f"chunk-01/{case}": NEW for case in CASES}   # whatever is drawn from chunk-01 differs
    box.rounds += [checks_pack(), reads(every), reads(every),
                   checker(CASES), checker(CASES), reads(every), reads(every)]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("passed", "")
    first = f"pool-{int(run_id.split('-')[1]) - 1}"
    assert kinds(project, first, "graph_result")[0]["code"] == "map_wrong"
    assert kinds(project, first, maps.WRONG)[0]["differed"] == 1
    assert not (project / "answers" / "chunk-01" / first / "agreed.json").exists()
    assert not (project / "answers" / "chunk-02" / first / "agreed.json").exists()
    assert mapped(project, run_id)[1]["reason"] == "wrong_before"
    record = json.loads((project / "answers" / "chunk-01" / run_id / "agreed.json").read_text())
    assert all(record["answers"][case] == NEW for case in CASES)


def test_a_differing_test_that_a_checker_passed_over_reads_its_chunk_whole_and_does_not_blame_the_map(project, box):
    path = agreed_then_edited(project, box)
    changed = {"chunk-01/case-2.json": NEW, "chunk-01/case-3.json": NEW}
    box.rounds += [checks_pack(), reads(changed), reads(changed), reads(changed), reads(changed)]
    run_id, result, _ = run(path, box)
    assert result == "passed" and kinds(project, run_id, maps.WRONG) == []
    signals = [each["signal"] for each in finished(project, run_id, "compare")]
    assert signals == ["sample_differs", "agreed"]


def test_no_chunk_is_agreed_by_the_map_before_the_whole_sample_has_been_compared(project, box, monkeypatch):
    from airlock_engine import sessions
    path = agreed_then_edited(project, box)
    monkeypatch.setattr(sessions, "MAX_CASES", 2)   # each session holds one chunk's two sampled cases
    wrong = {f"chunk-02/{case}": NEW for case in CASES}
    box.rounds += [checks_pack(), reads(), reads(), reads(wrong), reads(wrong)]
    box.rounds += [checker([]), checker([])] + [reads(wrong)] * 20
    run(path, box)
    first = next(run for run in (f"pool-{n}" for n in range(2, 9)) if kinds(project, run, maps.WRONG))
    one = finished(project, first, "compare")[0]
    assert one["signal"] == "more" and one["output"]["chunks"]["chunk-01"]["waiting"] == 0
    assert not (project / "answers" / "chunk-01" / first / "agreed.json").exists()


# When the map cannot be used

def unused(project, box, path):
    """A run whose checkers look at every older test: what the map stage gave."""
    box.rounds += [checker(["case-2.json"]), checker(["case-2.json"]), reads(), reads()]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("passed", "")
    assert roles(box) == ["checker", "checker", "reader", "reader"]
    signal, said = mapped(project, run_id)
    assert signal == "unused" and not box.rounds
    return said


def test_with_no_marks_every_older_test_is_checked_and_the_reason_is_said(project, box):
    said = unused(project, box, agreed_then_edited(project, box, mark=False))
    assert said["reason"] == "no_marks" and box.traced == []


def test_an_edit_with_no_entry_leaves_the_map_unused_and_is_named(project, box):
    said = unused(project, box, agreed_then_edited(project, box, leave_out=1))
    assert said["reason"] == "edit_missing" and "1 of 1 edits" in said["detail"] and box.traced == []


def test_marks_that_cannot_be_read_leave_the_map_unused(project, box):
    path = agreed_then_edited(project, box)
    (project / marks.FILE).write_text("{")
    assert unused(project, box, path)["reason"] == "bad_marks"


def test_a_marked_name_the_product_does_not_have_leaves_the_map_unused(project, box):
    said = unused(project, box, agreed_then_edited(project, box, places=("moments:wagOf",)))
    assert (said["reason"], said["detail"]) == ("unknown_place", "moments:wagOf")


@pytest.mark.parametrize("trial, reason", [({"changed": 2}, "order"), ({"traced": 0}, "no_trace"),
                                           ({"passed": 0}, "no_product"), ({"tests": 1}, "sandbox_failed")])
def test_a_trial_that_does_not_pass_leaves_the_map_unused_and_is_tried_again_next_time(project, box, trial, reason):
    path = agreed_then_edited(project, box)
    box.trial = trial
    assert unused(project, box, path)["reason"] == reason
    ledger = control.Ledger(project / ".airlock" / "ledger.db")
    try:
        found = maps.trial(ledger, "toy", maps.tracer(lanes.load(path).agree["agree-tests"].agree))
    finally:
        ledger.close()
    assert found["ok"] is False and found["reason"] == reason


@pytest.mark.parametrize("raised, reason", [
    (BuildFailed("no"), "build_failed"), (NoResults("no"), "sandbox_failed"), (SandboxError("no"), "sandbox_failed"),
    (NoResults("no", kind="trace_unknown"), "old_image"), (ValueError("no"), "error")])
def test_a_play_that_fails_leaves_the_map_unused(project, box, raised, reason):
    path = agreed_then_edited(project, box)

    def fails(**said):
        raise raised
    box.trace = fails
    assert unused(project, box, path)["reason"] == reason


def test_a_passed_trial_is_not_made_again_until_the_tracer_or_the_image_changes(project, box):
    path = agreed_then_edited(project, box)
    for turn in range(3):
        if turn == 2:
            (project / "trace.py").write_text("# the owner's own\n")
            path.write_text(path.read_text().replace("sample: 0.10}", "sample: 0.10, map: {trace: trace.py}}"))
        box.rounds += [checks_pack(), reads(), reads()]
        assert run(path, box)[1] == "passed"
        edit_spec(project / "spec", f"Rule number {turn}.")
        git(project / "spec", "commit", "-q", "-am", "edit")
        given = lanes.load(path).agree["agree-tests"].agree
        every = maps.every(maps.edits(given, {chunk: recheck.agreed(given.answers, chunk) for chunk in CHUNKS}))
        (project / marks.FILE).write_text(json.dumps({"refused_inputs": False, "edits": [
            {"edit": each.name, "places": [PLACE], "why": "x"} for each in every]}))
    assert [bool(each["trial"]) for each in box.traced] == [True, False, True]


def test_map_off_and_few_older_tests_start_no_map_stage_and_the_run_says_why(project, box, monkeypatch):
    path = agreed_then_edited(project, box)
    monkeypatch.setattr(maps, "MANY", 12)
    box.rounds += [checker([]), checker([]), reads(), reads()]
    run_id, *_ = run(path, box)
    assert kinds(project, run_id, "run_started")[0]["map"] == {"older": 12, "unused": "few"}
    assert finished(project, run_id, "map") == []
    path.write_text(path.read_text().replace("sample: 0.10}", "sample: 0.10, map: off}"))
    edit_spec(project / "spec", "Another rule.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    box.rounds += [checker([]), checker([]), reads(), reads()]
    run_id, *_ = run(path, box)
    assert kinds(project, run_id, "run_started")[0]["map"] == {"unused": "off"}


# A resumed run, and the record

def test_a_resumed_run_keeps_its_trace_and_is_refused_when_the_marks_have_changed(project, box):
    path = agreed_then_edited(project, box)

    def drops(root, command):
        raise KeyboardInterrupt
    box.rounds += [checks_pack(), drops, drops]
    with pytest.raises(BaseException):
        run(path, box)
    run_id = "pool-2"
    kept = (project / marks.FILE).read_text()
    (project / marks.FILE).write_text(kept.replace("the rule of the wage", "another reason"))
    with pytest.raises(control.CannotStart, match="the marks changed"):
        control.resume(path, run_id, services=Services(sandboxes=box, forge=forge.Local()))
    (project / marks.FILE).write_text(kept)
    box.rounds[:] = [reads(), reads()]
    assert control.resume(path, run_id, services=Services(sandboxes=box, forge=forge.Local()))[0] == "passed"
    assert len(box.traced) == 1


def test_the_ledger_holds_counts_and_never_a_test_the_map_picked(project, box):
    path = agreed_then_edited(project, box)
    box.rounds += [checks_pack("case-2.json"), reads(), reads()]
    run_id, *_ = run(path, box)
    for event in events(project, run_id):
        assert "case-" not in json.dumps(event.body)


# Before a change needs it: `airlock stubs` and `airlock check`

def stubs(path, box, lane="toy"):
    from airlock_engine import proof
    return proof.start(lanes.load(path), lane, services=Services(sandboxes=box, forge=forge.Local()))


def said_of_the_map(path):
    return [line.removeprefix("lane agree-tests: ") for line in checks.reading(path) if "map" in line or "marks" in line
            or "  edit " in line]


def test_stubs_on_the_ticket_lane_tries_the_map_early_and_check_says_it_is_ready(project, box):
    path = agreed_then_edited(project, box)
    assert said_of_the_map(path)[0].startswith("map: not tried yet: lane toy has delivered nothing")
    run_id, result, _ = stubs(path, box)
    assert result == "passed"
    assert kinds(project, run_id, maps.SAID) == [{"line": "map: ready"}]
    assert box.traced[-1]["tests"] == [] and len(box.traced[-1]["trial"]) == 12
    assert said_of_the_map(path) == ["map: ready; the trial on lane toy passed"]


@pytest.mark.parametrize("trial", [{"changed": 3}, None])
def test_a_trial_that_fails_or_cannot_be_made_never_changes_what_stubs_gives(project, box, trial):
    path = agreed_then_edited(project, box)
    if trial is None:
        box.trace = lambda **said: 1 / 0
    else:
        box.trial = trial
    run_id, result, reason = stubs(path, box)
    assert (result, reason) == ("passed", "")
    line, = [each["line"] for each in kinds(project, run_id, maps.SAID)]
    assert line.startswith("map: not tried (ZeroDivisionError)" if trial is None else "map: cannot be used")
    if trial is not None:
        assert "3 of 12 tests" in line and said_of_the_map(path)[0].startswith("map: cannot be used as things are")


def test_stubs_tries_no_map_when_no_older_test_is_there(project, box):
    path = project_with(project, text=LANE)
    run_id, result, _ = stubs(path, box)
    assert result == "passed" and box.traced == [] and kinds(project, run_id, maps.SAID) == []


def test_check_names_each_edit_with_no_entry_and_the_skill_that_says_how_to_write_it(project, box):
    path = agreed_then_edited(project, box, mark=False)
    found = said_of_the_map(path)
    assert "12 older tests will be checked, and 1 of the 1 edits" in found[1] and "airlock-write-marks" in found[1]
    assert found[2].endswith("in SPEC.md: A job sent back to the queue keeps its place.")
    marked(project)
    assert len(said_of_the_map(path)) == 1
    (project / marks.FILE).write_text("{")
    assert "the marks cannot be used: marks.json is not JSON" in said_of_the_map(path)[1]


def test_check_names_a_marked_function_that_the_product_did_not_have(project, box):
    path = agreed_then_edited(project, box, places=(PLACE, "moments:wagOf"))
    stubs(path, box)
    assert said_of_the_map(path)[1].endswith("when airlock last looked, so the marks may be wrong: moments:wagOf")


def test_check_says_why_the_map_cannot_be_used_on_a_lane(project, box):
    path = project_with(project, text=LANE)
    text = path.read_text()
    path.write_text(text.replace("sample: 0.10}", "sample: 0.10, map: off}"))
    assert said_of_the_map(path) == ["map: off; the checkers look at every older test"]
    path.write_text(text.replace("holdouts:   holdouts\n", "holdouts:   elsewhere\n", 1))
    (project / "elsewhere").mkdir()
    assert "no ticket lane uses these hidden tests" in said_of_the_map(path)[0]


def test_the_map_s_settings_are_held_to_what_is_there(project, box):
    path = project_with(project, text=LANE.replace("sample: 0.10}", "sample: 0.10, map: {lane: none, trace: gone.py, marks: spec/marks.json}}"))
    found = " ".join(lanes.problems(lanes.load(path)))
    assert "recheck.map.lane names none" in found and "recheck.map.trace is not a file" in found
    assert "recheck.map.marks is inside the specification" in found


# What the owner is told

def text_of(project, run_id):
    ledger = control.Ledger(project / ".airlock" / "ledger.db")
    try:
        return report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()


def test_the_report_and_the_page_give_the_map_s_counts_and_never_a_test(project, box):
    path = agreed_then_edited(project, box)
    box.rounds += [checks_pack("case-2.json"), reads(), reads()]
    run_id, *_ = run(path, box)
    said = text_of(project, run_id)
    assert "map: 4 of 12 older tests picked, 8 left out; 1 checker $0.05" in said
    assert "rechecked: 1 case listed and read again, 3 carried; the map left out 4" in said
    assert "sample: 2 cases the checker and the map left out read as well (1 of them left out by the map), none differed" in said
    ledger = control.Ledger(project / ".airlock" / "ledger.db")
    try:
        made = view.export(ledger.run(run_id), ledger.events(run_id), title=None, body=None, forge=None, graph=None)
    finally:
        ledger.close()
    ended = {each["stage"]: each for each in made["items"] if each["kind"] == "stage_finished"}
    assert (ended["map"]["picked"], ended["map"]["left"], ended["map"]["packs"], ended["map"]["unmapped"]) == (4, 8, 1, None)
    assert (ended["pack-1"]["cases"], ended["pack-1"]["touched"], ended["recheck-1"]["sampled_left"]) == (4, 2, 1)
    assert "case-" not in json.dumps(made) and PLACE not in json.dumps(made)


def test_the_report_says_why_the_map_was_not_used_and_which_pack_gave_no_list(project, box):
    path = agreed_then_edited(project, box, mark=False)
    box.rounds += [checker([]), checker([]), reads(), reads()]
    run_id, *_ = run(path, box)
    assert "map: not used, the checkers looked at every older test (the change to the rules has no marks)" in text_of(project, run_id)
    edit_spec(project / "spec", "One more rule.")
    git(project / "spec", "commit", "-q", "-am", "edit")
    given = lanes.load(path).agree["agree-tests"].agree
    every = maps.every(maps.edits(given, {chunk: recheck.agreed(given.answers, chunk) for chunk in CHUNKS}))
    (project / marks.FILE).write_text(json.dumps({"refused_inputs": False, "edits": [
        {"edit": each.name, "places": [PLACE], "why": "x"} for each in every]}))
    box.rounds += [checker(None, raw=b"not json"), reads(), reads()]
    run_id, *_ = run(path, box)
    assert "pack-1: no list, so every test of it was read again (the checker's list is not a JSON array" in text_of(project, run_id)
