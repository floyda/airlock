"""An agreement lane with `writer`: a worker in a sandbox of its own writes inputs for the criteria that have too few
cases, before any reader starts. It is handed no answer, its files come out as data, and nothing it says of a case
reaches a reader."""
import json
import re
import shutil

import pytest

from airlock_engine import checks, control, crossing, follow, forge, lanes, replay, report
from airlock_engine.context import Services
from airlock_engine.stages import write_cases
from airlock_sandbox.session import Ran
from airlock_engine.ledger import Ledger
from engine_helpers import FakeMeter, FakeSandboxes, says
from test_side_by_side import spending
from test_agreement_scenarios import SCENARIOS, events, finished, project_with

WRITER = SCENARIOS.replace(
    "      readers:", "      writer: {model: claude-sonnet-5-5, usd: 0.50, format: case.schema.json, each: 2}\n      readers:")
SHAPE = {"type": "object", "required": ["args", "clause"], "additionalProperties": False,
         "properties": {"args": {"type": "array", "items": {"type": "string"}}, "clause": {"enum": ["one", "two"]}}}


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def lane(project, *, text=WRITER, chunks=(), criteria=("AC-01", "AC-02")):
    path = project_with(project, text=text, chunks=chunks)
    if not chunks:
        shutil.rmtree(project / "cases" / "chunk-01")
    (project / "case.schema.json").write_text(json.dumps(SHAPE))
    for file in (project / "holdouts" / "airlock.yaml", project / "holdouts" / "scenarios" / "fixture.yaml"):
        file.write_text(re.sub(r"(?m)^criteria:.*$", f"criteria: [{', '.join(criteria)}]", file.read_text()))
    return path


def case(*args, clause="one"):
    return json.dumps({"args": list(args), "clause": clause})


def writes(cases: dict, lines: list | None = None, **said):
    """A writer's round: each case by its name, with the criteria it tries and whether it is at a limit."""
    def act(root, command):
        for name, (data, _, _) in cases.items():
            if data is not None:
                (root / "new" / name).write_bytes(data.encode() if isinstance(data, str) else data)
        told = [json.dumps({"case": name, "tries": tries, "at_limit": limit})
                for name, (_, tries, limit) in cases.items()] + (lines or [])
        (root / "written.jsonl").write_text("".join(f"{line}\n" for line in told))
        return says(**said), Ran(0, b"", b"")
    return act


def agrees():
    """A reader's round: the same answer to every case it was handed."""
    def act(root, command):
        for each in sorted(p for p in (root / "cases").rglob("*") if p.is_file()):
            out = root / "answers" / f"{each.relative_to(root / 'cases')}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text('{"exit": 0, "stdout": {"n": 1}}')
        return says(), Ran(0, b"", b"")
    return act


ENOUGH = {"a.json": (case("1"), ["AC-01"], True), "b.json": (case("2"), ["AC-01"], False),
          "c.json": (case("3", clause="two"), ["AC-02"], True), "d.json": (case("4", clause="two"), ["AC-02"], False)}


def services(box):
    return Services(sandboxes=box, forge=forge.Local())


def run(path, box, chunk=None):
    return control.start(path, "agree-tests", chunk, services=services(box))


def roles(box):
    return [each["role"] for each in box.opened if each.get("role")]


def kept(project):
    return {str(p.relative_to(project / "cases")): p.read_text()
            for p in sorted((project / "cases").glob("written-*/*"))}


def runs(project):
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        return [(each.run_id, each.ticket) for each in ledger.runs()]
    finally:
        ledger.close()


def given(path):
    return lanes.load(path).agree["agree-tests"].agree


# The lane file and `check`

def test_a_writer_needs_scenarios_since_the_criteria_come_from_their_manifest(project):
    with pytest.raises(lanes.LaneError, match="writer needs scenarios"):
        lane(project, text=WRITER.replace("      scenarios: {template: scenarios.yaml, holdouts: holdouts}\n", ""))


def test_a_lane_with_no_writer_has_the_graph_hash_it_had(project):
    before = lanes.load(project_with(project)).agree_hash("agree-tests")
    assert lanes.load(lane(project)).agree_hash("agree-tests") != before
    assert lanes.load(project_with(project)).agree_hash("agree-tests") == before


def test_check_takes_an_empty_cases_folder_on_a_lane_with_a_writer_and_notes_what_it_will_write(project):
    path = lane(project)
    assert not [each for each in checks.problems(path) if "agree-tests" in each]
    said = [each for each in checks.notes(path) if "before the readers start" in each]
    assert len(said) == 1 and "(AC-01, AC-02)" in said[0] and "$0.50 a session" in said[0]


@pytest.mark.parametrize("old, new, says_", [
    ("usd: 0.50", "usd: 9.50", "writer.usd ($9.50) is above"),
    ("model: claude-sonnet-5-5, usd", "model: nobody, usd", "writer model nobody has no price"),
    ("format: case.schema.json", "format: none.json", "writer.format is not a file"),
])
def test_check_refuses_a_writer_that_could_not_run(project, old, new, says_):
    path = lane(project, text=WRITER.replace(old, new))
    assert any(says_ in each for each in checks.problems(path))


def test_check_refuses_a_shape_that_is_no_schema_or_is_among_the_hidden_tests(project):
    path = lane(project)
    (project / "case.schema.json").write_text("{")
    assert any("writer.format:" in each for each in checks.problems(path))
    (project / "holdouts" / "case.json").write_text("{}")
    path = lane(project, text=WRITER.replace("format: case.schema.json", "format: holdouts/case.json"))
    assert any("writer.format is inside, or holds, hidden tests" in each for each in checks.problems(path))


# What happens

def test_the_writer_runs_first_in_a_run_of_its_own_and_the_readers_then_read_what_it_wrote(project, box):
    path = lane(project)
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    run_id, result, reason = run(path, box)
    assert (result, runs(project)) == ("passed", [("case-writer-1", "case-writer"), ("written-01-1", "written-01")]), reason
    assert roles(box)[:3] == ["writer", "reader", "reader"]
    assert list(kept(project).values()) == [case("1"), case("2"), case("3", clause="two"), case("4", clause="two")]
    assert sorted(box.opened[1]["cases"]) == [f"w01-00{n}.json" for n in (1, 2, 3, 4)]


def test_the_writer_is_handed_the_spec_the_shape_the_criteria_and_the_inputs_there_and_nothing_else(project, box):
    path = lane(project, chunks=("chunk-01",))
    (project / "answers" / "chunk-01").mkdir()
    (project / "answers" / "chunk-01" / "latest").write_text("chunk-01-1")
    box.rounds += [writes(ENOUGH), *[agrees()] * 4]
    run(path, box)
    first = box.opened[0]
    assert first["files"] == ["case.schema.json", "cases", "new", "spec", "wanted.json"]
    assert first["cases"] == ["chunk-01/case-1.json", "chunk-01/case-2.json"]
    assert first["wanted"] == {"write_for": ["AC-01", "AC-02"], "criteria": ["AC-01", "AC-02"], "each": 2,
                               "most": 8, "case_kb": 64}
    command = box.commands[0]
    assert command[command.index("-p") + 1] == crossing.writer_prompt()
    assert command[command.index("--model") + 1] == "claude-sonnet-5-5"
    assert "WebSearch" not in command[command.index("--tools") + 1]


def test_the_writer_prompt_is_fixed_and_forbids_saying_what_the_result_should_be():
    said = crossing.writer_prompt()
    assert "@" not in said and "Never write, in a case, its name or anywhere else, what the result should be" in said


def test_nothing_the_writer_said_or_named_reaches_a_reader(project, box):
    path = lane(project)
    named = {"expect-exit-2.json": (case("1"), ["AC-01"], True), **{k: v for k, v in ENOUGH.items() if k != "a.json"}}
    box.rounds += [writes(named), agrees(), agrees()]
    run(path, box)
    for reader in box.opened[1:3]:
        held = [str(p.relative_to(reader["root"])) for p in reader["root"].rglob("*")]
        assert not [each for each in held if "expect" in each or "written" in each or ".written" in each]


def test_a_criterion_it_could_not_find_enough_for_is_named_and_not_asked_about_again_until_the_spec_changes(project, box):
    path = lane(project)
    few = {name: each for name, each in ENOUGH.items() if name != "d.json"}
    box.rounds += [writes(few), agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    output = finished(project, "case-writer-1", "write_cases")[0]["output"]
    assert output["few"] == ["AC-02"] and output["counts"]["AC-01"] == {"cases": 2, "at_limit": 1}
    assert write_cases.due(given(path)) == []
    with pytest.raises(control.CannotStart) as caught:
        run(path, box)
    assert caught.value.code == "no_ticket_waiting"
    (project / "spec" / "SPEC.md").write_text("# another\n")
    assert write_cases.due(given(path)) == ["AC-02"]


def test_a_lane_that_asks_for_more_cases_than_before_has_a_writer_asked_again_on_the_same_spec(project, box):
    path = lane(project)
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    assert run(path, box)[1] == "passed" and write_cases.due(given(path)) == []
    path.write_text(path.read_text().replace("each: 2", "each: 3"))
    assert write_cases.due(given(path)) == ["AC-01", "AC-02"]
    more = {"e.json": (case("5"), ["AC-01", "AC-02"], False)}
    box.rounds += [writes(more), agrees(), agrees()]
    assert run(path, box)[1] == "passed" and write_cases.due(given(path)) == []


def test_a_later_writer_adds_to_what_is_said_of_a_case_and_takes_nothing_from_it(project, box):
    """A later writer is asked about the criteria that are short then, and may name those alone for an older case."""
    path = lane(project)
    both = {name: (data, ["AC-01", "AC-02"], limit) for name, (data, _, limit) in list(ENOUGH.items())[:2]}
    box.rounds += [writes(both), agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    manifest = project / "holdouts" / "airlock.yaml"
    manifest.write_text(manifest.read_text().replace("AC-02]", "AC-02, AC-03]"))
    said = [json.dumps({"case": f"written-01/w01-00{n}.json", "tries": ["AC-03"], "at_limit": False}) for n in (1, 2)]
    box.rounds += [writes({}, said)]
    assert run(path, box)[1] == "passed"
    assert write_cases.counts(given(path)) == {each: {"cases": 2, "at_limit": 1} for each in ("AC-01", "AC-02", "AC-03")}
    assert write_cases.due(given(path)) == []


def test_a_report_says_where_a_reader_s_closing_summary_is_and_never_shows_it(project, box):
    """Whoever reads a report may write the tickets, and a reader that met the cases can name what they try."""
    def told(act):
        def acted(root, command):
            _, ran = act(root, command)
            return says(text="I met MARKER-88"), ran
        return acted
    path = lane(project)
    box.rounds += [told(writes(ENOUGH)), told(agrees()), told(agrees())]
    run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        texts = {each.run_id: report.report_text(each, ledger.events(each.run_id)) for each in ledger.runs()}
    finally:
        ledger.close()
    assert len(texts) == 2 and "MARKER-88" not in "".join(texts.values())
    assert "so it is not shown to whoever writes the tickets" in texts["written-01-1"]


def test_check_does_not_hold_the_spec_s_own_words_in_a_written_case_against_the_spec(project, box):
    path = lane(project)
    (project / "spec" / "SPEC.md").write_text("Such as the word peculiar-value.\n")
    quoting = {**ENOUGH, "a.json": (case("peculiar-value"), ["AC-01"], True)}
    box.rounds += [writes(quoting), agrees(), agrees()]
    run(path, box)
    assert not [each for each in checks.notes(path) if "word for word" in each]
    (project / "cases" / "by-hand").mkdir()
    (project / "cases" / "by-hand" / "one.json").write_text(case("another-value"))
    (project / "spec" / "SPEC.md").write_text("Such as the word peculiar-value, or another-value.\n")
    assert [each for each in checks.notes(path) if "word for word" in each]


def test_a_lane_with_enough_cases_starts_no_writer_and_neither_does_a_named_chunk(project, box):
    path = lane(project)
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    run(path, box)
    assert write_cases.due(given(path)) == []
    manifest = project / "holdouts" / "airlock.yaml"
    manifest.write_text(manifest.read_text().replace("AC-02]", "AC-02, AC-03]"))
    assert write_cases.due(given(path)) == ["AC-03"]
    box.rounds += [agrees(), agrees()]
    before = len(box.opened)
    run(path, box, "written-01")
    assert "writer" not in [each.get("role") for each in box.opened[before:]]


def test_cases_written_by_hand_count_once_the_writer_has_said_what_they_try(project, box):
    path = lane(project, chunks=("chunk-01",))
    lines = [json.dumps({"case": f"chunk-01/case-{n}.json", "tries": [f"AC-0{n}"], "at_limit": False}) for n in (1, 2)]
    box.rounds += [writes({"a.json": ENOUGH["a.json"], "c.json": ENOUGH["c.json"]}, lines), *[agrees()] * 2]
    run(path, box)
    found = finished(project, "case-writer-1", "write_cases")[0]["output"]
    assert found["few"] == [] and [each["cases"] for each in found["counts"].values()] == [2, 2] and found["written"] == 2


def test_cases_already_agreed_count_by_the_scenario_written_from_them(project, box):
    path = project_with(project)
    box.rounds += [agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    path = lane(project, chunks=("chunk-01",))
    assert {name: each["cases"] for name, each in write_cases.counts(given(path)).items()} == {"AC-01": 1, "AC-02": 1}


def test_a_criterion_retired_or_judged_by_a_person_gets_no_cases(project):
    path = lane(project)
    manifest = project / "holdouts" / "airlock.yaml"
    manifest.write_text(manifest.read_text() + "\nby_person: [AC-02]\n")
    assert write_cases.due(given(path)) == ["AC-01"]


# What it wrote is data

def test_a_case_that_is_out_of_shape_repeated_too_large_missing_or_no_json_is_dropped_and_counted(project, box):
    path = lane(project)
    bad = {"x1.json": ('{"args": [1], "clause": "one"}', ["AC-01"], False),
           "x2.json": ('{"clause":"one","args":["1"]}', ["AC-01"], False),   # a.json again, in another order
           "x3.json": (case("y" * 70_000), ["AC-01"], False), "x4.json": (None, ["AC-01"], False),
           "x5.json": ("{", ["AC-01"], False)}
    lines = ["not json", json.dumps({"case": "../out.json", "tries": ["AC-01"]}),
             json.dumps({"case": "b2.json", "tries": ["AC-99"]}), json.dumps({"case": "nine/case-1.json", "tries": ["AC-01"]})]
    box.rounds += [writes({**ENOUGH, **bad}, lines), agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    found = finished(project, "case-writer-1", "write_cases")[0]["output"]
    assert found["written"] == 4 and len(kept(project)) == 4
    assert found["dropped"] == {"bad_line": 3, "missing": 2, "not_in_shape": 1, "repeated": 1, "too_large": 1, "not_json": 1}


def test_a_link_among_its_cases_is_never_followed(project, box):
    path = lane(project)
    (project / "private.json").write_text(case("PRIVATE"))

    def links(root, command):
        (root / "new" / "l.json").symlink_to(project / "private.json")
        return writes({"l.json": (None, ["AC-01"], False), **ENOUGH})(root, command)
    box.rounds += [links, agrees(), agrees()]
    run(path, box)
    assert not any("PRIVATE" in each for each in kept(project).values()) and len(kept(project)) == 4


def test_a_case_over_the_number_asked_for_is_dropped(project, box):
    path = lane(project)
    many = {f"m{n}.json": (case(str(n)), ["AC-01", "AC-02"], False) for n in range(11)}
    box.rounds += [writes(many), agrees(), agrees()]
    run(path, box)
    found = finished(project, "case-writer-1", "write_cases")[0]["output"]
    assert found["written"] == 8 and found["dropped"] == {"over_most": 3}


def test_new_cases_go_in_chunks_that_hold_no_more_than_the_lane_allows(project, box, monkeypatch):
    monkeypatch.setattr(write_cases, "A_CHUNK", 3)
    path = lane(project)
    (project / "answers" / "written-01").mkdir()   # a name already used is passed over
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    run(path, box)
    assert list(kept(project)) == ["written-02/w02-001.json", "written-02/w02-002.json", "written-02/w02-003.json",
                                   "written-03/w03-001.json"]


def test_a_writer_that_gave_nothing_is_run_once_more_and_then_the_run_stops_with_no_reader_started(project, box):
    path = lane(project)
    nothing = lambda root, command: (says(), Ran(0, b"", b""))   # noqa: E731
    box.rounds += [nothing, nothing]
    run_id, result, reason = run(path, box)
    assert (run_id, result) == ("case-writer-1", "stopped") and reason.startswith("writer_failed")
    assert roles(box) == ["writer", "writer"] and kept(project) == {}
    with pytest.raises(control.CannotStart, match="run the lane again: airlock run --lane agree-tests$"):
        control.resume(path, run_id, services=services(box))


def test_a_writer_that_finds_nothing_to_add_passes_and_is_not_asked_again(project, box):
    path = lane(project, chunks=("chunk-01",))
    box.rounds += [writes({}), agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    assert roles(box).count("writer") == 1 and write_cases.due(given(path)) == []


def test_a_case_that_holds_the_credential_even_escaped_stops_the_run_and_nothing_is_kept(project, box):
    path = lane(project)
    spelt = json.dumps({"args": ["@"], "clause": "one"}).replace("@", "".join(f"\\u{ord(c):04x}" for c in "sk-secret"))
    box.rounds.append(writes({"a.json": (spelt, ["AC-01"], False)}))
    box.secret = "sk-secret"
    _, result, reason = run(path, box)
    assert result == "stopped" and reason.startswith("secret_in_repo") and kept(project) == {}


# Money, and what is shown

def over_its_cap(cases):
    def act(root, command):
        lines, ran = writes(cases)(root, command)
        return [lines[0], spending(0.60)] + lines[1:], ran
    return act


def test_what_a_writer_had_written_when_it_reached_its_cap_is_kept_and_the_readers_start(project, box):
    path = lane(project)
    box.rounds += [over_its_cap(ENOUGH), agrees(), agrees()]
    assert run(path, box)[1] == "passed"
    found = finished(project, "case-writer-1", "write_cases")[0]
    assert found["signal"] == "written" and len(kept(project)) == 4
    assert found["output"]["ended_by"] == "budget" and found["cost_usd"] >= 0.50
    assert any("reached its limit" in line for line in write_cases.lines(found["output"]))


def test_a_writer_that_reached_its_cap_with_nothing_written_fails_the_run_and_no_reader_starts(project, box):
    path = lane(project)
    box.rounds.append(over_its_cap({}))
    _, result, reason = run(path, box)
    assert result == "failed" and reason.startswith("over_budget") and roles(box) == ["writer"]


def test_the_writer_s_sandbox_is_named_at_the_meter_on_a_metered_lane(project, box):
    meter = FakeMeter()
    path = lane(project, text=WRITER.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    given_ = Services(sandboxes=box, forge=forge.Local(), meter=meter)
    assert control.start(path, "agree-tests", None, services=given_)[1] == "passed"
    assert any(name.startswith("airlock-cases-") for name, _ in meter.beats)
    assert box.opened[0]["meter"]["web_search"] is False


def test_follow_counts_a_lane_short_of_cases_as_work_left(project, box):
    path = lane(project)
    box.rounds += [writes(ENOUGH), agrees(), agrees()]
    site = follow.Follower(path, "agree-tests", services=services(box))
    site._any_left()   # raises when there is nothing to do
    assert site.run().reason == "no_ticket_waiting"
    assert [each for each, _ in runs(project)] == ["case-writer-1", "written-01-1"]


def test_the_ledger_and_the_export_hold_counts_and_never_a_case_or_what_the_writer_said(project, box):
    path = lane(project)
    marked = {**ENOUGH, "a.json": (case("MARKER-77"), ["AC-01"], True)}
    box.rounds += [writes(marked, text="I wrote MARKER-77"), agrees(), agrees()]
    run(path, box)
    assert "MARKER-77" not in json.dumps([each.body for each in events(project, "case-writer-1")])
    config = lanes.load(path)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        row = next(each for each in ledger.runs() if each.run_id == "case-writer-1")
        made = replay.Reader(config, ledger, row).export()
        text = report.status_text(row, ledger.events(row.run_id), running=False)
        listed = report.list_text(config, ledger)
    finally:
        ledger.close()
    assert "MARKER-77" not in json.dumps(made) + text
    assert made["run"]["kind"] == "case writer" and made["graph"] == [{"stage": "write_cases"}]
    done = next(each for each in made["items"] if each["kind"] == "stage_finished")
    assert (done["written"], done["few"]) == (4, [])
    assert "cases written: 4, in written-01\nwhat the lane's 4 cases try" in text
    assert "  AC-01: 2 cases, 1 at a limit" in text and "not used: none" in text
    assert "fewer than" not in listed
