"""Every case an agreement run must read is shared among as few reader sessions as hold them, whichever chunk it is
from, once every chunk has been checked (airlock-lab design note 2026-12-22-airlock-faster-agreement-design.md)."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from airlock_engine import agreement, control, forge, lanes, report, sessions
from airlock_engine.context import Context, Services, Tally
from airlock_engine.ledger import Ledger
from airlock_sandbox.session import Ran
from engine_helpers import FakeSandboxes, edit_spec, git, says, spec_checkout
from test_agreement_recheck import SAMPLED
from test_agreement_scenarios import events, project_with

TEN = tuple(f"chunk-{number:02d}" for number in range(1, 11))
ANSWER = '{"exit": 0, "stdout": {"n": 1}}'
OTHER = '{"exit": 0, "stdout": {"n": 2}}'


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


def run(path, box, **given):
    return control.start(path, "agree-tests", services=Services(sandboxes=box, forge=forge.Local()), **given)


def filled(project, chunks, cases: int, text=SAMPLED):
    """A project whose chunks each hold this many small cases."""
    path = project_with(project, text=text, chunks=chunks)
    for chunk in chunks:
        for number in range(3, cases + 1):
            (project / "cases" / chunk / f"case-{number}.json").write_text(json.dumps({"args": [str(number)],
                                                                                       "clause": "one"}))
    return path


def reads(changed: dict | None = None, cost: float = 0.01, handed: list | None = None):
    """A reader that answers every case it is handed, with any in `changed` answered so instead."""
    def act(root: Path, command: list[str]):
        cases = sorted(str(p.relative_to(root / "cases")) for p in (root / "cases").rglob("*") if p.is_file())
        if handed is not None:
            handed.append(cases)
        for case in cases:
            made = root / "answers" / f"{case}.json"
            made.parent.mkdir(parents=True, exist_ok=True)
            made.write_text((changed or {}).get(case, ANSWER))
        return says(cost=cost), Ran(0, b"", b"")
    return act


def checks(*listed: str, cost: float = 0.05):
    def act(root: Path, command: list[str]):
        (root / "touched.json").write_text(json.dumps(list(listed)))
        return says(cost=cost), Ran(0, b"", b"")
    return act


def edited(project, box, chunks=TEN, cases: int = 10, text=SAMPLED):
    """Every chunk agreed, then the specification edited: each is stale, and a checker can carry its cases."""
    path = filled(project, chunks, cases, text)
    spec_checkout(project / "spec")
    box.rounds += [reads()] * 2
    assert run(path, box)[1] == "passed"
    edit_spec(project / "spec")
    git(project / "spec", "commit", "-q", "-am", "edit")
    return path


def finished(project, run_id, stage: str) -> list[dict]:
    return [each.body for each in events(project, run_id)
            if each.kind == "stage_finished" and str(each.body["stage"]).startswith(stage)]


def kept(project, run_id, chunk) -> dict:
    return json.loads((project / "answers" / chunk / run_id / "agreed.json").read_text())


def sampled(project, run_id) -> set[str]:
    """Every case the run's checks drew to be read again, as <chunk>/<case>."""
    return {f"{each['output']['chunk']}/{case}" for each in finished(project, run_id, "recheck-")
            for case in json.loads(Path(each["output"]["sampled_file"]).read_text())}


def test_every_touched_sampled_and_new_case_is_handed_to_both_readers_exactly_once(project, box, monkeypatch):
    path = edited(project, box)
    (project / "cases" / "chunk-11").mkdir()   # never agreed: every case of it is new
    for number in (1, 2, 3):
        (project / "cases" / "chunk-11" / f"case-{number}.json").write_text(json.dumps({"args": [], "clause": "one"}))
    monkeypatch.setattr(sessions, "MAX_CASES", 12)
    handed: list = []
    box.rounds += [checks("case-1.json", "case-4.json") for _ in TEN] + [reads(handed=handed)] * 20
    run_id, result, _ = run(path, box)
    assert result == "passed"
    wanted = sorted([f"{chunk}/{case}" for chunk in TEN for case in ("case-1.json", "case-4.json")]
                    + [f"chunk-11/case-{number}.json" for number in (1, 2, 3)] + sorted(sampled(project, run_id)))
    assert len(sampled(project, run_id)) == 20 and len(wanted) == 43
    assert sorted(case for each in handed for case in each) == sorted(wanted * 2)
    for number in (1, 2):   # and each reader has every one of them once
        assert sum(each["output"]["cases"] for each in finished(project, run_id, f"read-{number}")) == 43


def test_cases_that_fit_one_session_are_read_by_one_pair_of_readers(project, box):
    path = edited(project, box)
    before = len(box.opened)
    box.rounds += [checks("case-1.json") for _ in TEN] + [reads()] * 2
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("pool-2", "passed")
    assert [each["role"] for each in box.opened[before:]] == ["checker"] * 10 + ["reader"] * 2


def test_checked_chunks_whose_cases_come_to_more_than_chunk_kb_are_still_one_run(project, box):
    text = SAMPLED.replace("      readers:", "      chunk_kb: 64\n      readers:", 1)
    path = filled(project, TEN[:3], 3, text)
    for chunk in TEN[:3]:
        (project / "cases" / chunk / "case-3.json").write_text(json.dumps({"args": ["x" * 50000], "clause": "one"}))
    spec_checkout(project / "spec")
    box.rounds += [reads()] * 6
    assert run(path, box)[:2] == ("chunk-03-1", "passed")   # read whole: a run for each
    edit_spec(project / "spec")
    git(project / "spec", "commit", "-q", "-am", "edit")
    lane = lanes.load(path).agree["agree-tests"]
    assert agreement.pools(lane, list(TEN[:3]), TEN[:3]) == [TEN[:3]]
    (project / "cases" / "answer.schema.json").write_text('{"type": "array"}')   # no agreed answer fits: nothing can be carried
    assert agreement.pools(lane, list(TEN[:3]), TEN[:3]) == [(chunk,) for chunk in TEN[:3]]


def test_cases_over_the_limit_are_split_into_the_fewest_sessions_that_hold_them(project, box, monkeypatch):
    path = edited(project, box)
    monkeypatch.setattr(sessions, "MAX_CASES", 10)
    box.rounds += [checks("case-1.json") for _ in TEN] + [reads()] * 6   # 10 touched and 20 drawn
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["output"]["cases"] for each in finished(project, run_id, "read-1")] == [10, 10, 10]
    assert [each["signal"] for each in finished(project, run_id, "compare")] == ["more", "more", "agreed"]


@pytest.mark.parametrize("sizes, limit, wanted", [
    ([1] * 300, 384, 1), ([1] * 301, 384, 2), ([1] * 900, 9000, 3), ([200, 200, 100], 300, 2), ([], 10, 0)])
def test_sessions_hold_at_most_300_cases_and_the_lane_s_chunk_kb(sizes, limit, wanted):
    assert sessions.many(sizes, limit) == wanted


def test_a_session_s_cases_never_come_to_more_than_the_lane_s_chunk_kb(project, box):
    text = SAMPLED.replace("      readers:", "      chunk_kb: 64\n      readers:", 1)
    path = filled(project, TEN[:2], 4, text)
    for chunk, case in ((TEN[0], 3), (TEN[0], 4)):   # one chunk that no session holds whole
        (project / "cases" / chunk / f"case-{case}.json").write_text(json.dumps({"args": ["x" * 25000], "clause": "one"}))
    handed: list = []
    box.rounds += [reads(handed=handed)] * 6
    assert run(path, box)[1] == "passed"
    for each in handed:
        assert sum((project / "cases" / case).stat().st_size if "/" in case else
                   (project / "cases" / TEN[0] / case).stat().st_size for case in each) <= 64 * 1024


def test_a_chunk_that_must_be_read_whole_has_every_case_read_beside_the_touched_cases_of_others(project, box):
    path = edited(project, box, TEN[:3])
    handed: list = []
    def broken(root, command):
        (root / "touched.json").write_text("not a list")
        return says(cost=0.05), Ran(0, b"", b"")
    box.rounds += [checks("case-1.json"), broken, checks("case-1.json"), reads(handed=handed), reads(handed=handed)]
    run_id, result, _ = run(path, box)
    assert result == "passed" and handed[0] == handed[1]
    assert [case for case in handed[0] if case.startswith("chunk-02/")] == sorted(
        f"chunk-02/case-{number}.json" for number in range(1, 11))
    for chunk in (TEN[0], TEN[2]):
        assert len([case for case in handed[0] if case.startswith(chunk)]) == 3   # touched, and two drawn


def test_one_chunk_handed_back_leaves_the_others_agreed(project, box):
    path = edited(project, box)
    box.rounds += [checks("case-1.json") for _ in TEN] + [reads(), reads({"chunk-04/case-1.json": OTHER})]
    run_id, result, reason = run(path, box)
    assert (result, reason) == ("failed", "not_agreed")
    others = [chunk for chunk in TEN if chunk != "chunk-04"]
    assert [chunk for chunk in TEN if (project / "answers" / chunk / "latest").read_text().strip() == run_id] == others
    assert agreement.waiting(lanes.load(path).agree["agree-tests"]) == ["chunk-04"]


def test_a_chunk_read_over_two_sessions_is_compared_once_with_every_answer(project, box, monkeypatch):
    path = filled(project, TEN[:1], 10)
    monkeypatch.setattr(sessions, "MAX_CASES", 6)
    split = {"case-10.json": OTHER, "case-9.json": OTHER}   # one read in each session
    box.rounds += [reads(), reads(split), reads(), reads(split)]
    run_id, result, _ = run(path, box)
    assert (run_id, result) == ("chunk-01-1", "failed")
    found = json.loads((project / "answers" / "chunk-01" / run_id / "disagreements-1.json").read_text())
    assert [each["case"] for each in found["disagreed"]] == ["case-10.json", "case-9.json"] and found["cases"] == 10
    assert [each["output"]["cases"] for each in finished(project, run_id, "read-2")] == [6, 4]


def test_split_cases_are_read_again_beside_cases_not_yet_read(project, box, monkeypatch):
    path = edited(project, box, TEN[:2], text=SAMPLED.replace("      readers:", "      relook: {max: 10}\n      readers:", 1))
    monkeypatch.setattr(sessions, "MAX_CASES", 12)
    every, handed = [f"case-{number}.json" for number in range(1, 11)], []
    box.rounds += [checks(*every), checks(*every), reads(), reads({"chunk-01/case-5.json": OTHER}),
                   reads(handed=handed), reads()]
    run_id, result, _ = run(path, box)
    # All ten of chunk-01 and two of chunk-02 in the first session; then the split case and chunk-02's other eight.
    assert result == "passed" and len(handed[0]) == 9 and "chunk-01/case-5.json" in handed[0]
    assert kept(project, run_id, "chunk-01")["relooked"] == ["case-5.json"]
    assert len(kept(project, run_id, "chunk-02")["answers"]) == 10


def test_a_sample_that_differs_has_the_rest_of_its_chunk_read_over_as_many_sessions_as_it_takes(
        project, box, monkeypatch):
    path = edited(project, box, TEN[:1])
    monkeypatch.setattr(sessions, "MAX_CASES", 4)
    changed = {f"case-{number}.json": OTHER for number in range(1, 11)}
    box.rounds += [checks("case-1.json")] + [reads(changed)] * 6
    run_id, result, _ = run(path, box)
    assert result == "passed"
    assert [each["output"]["cases"] for each in finished(project, run_id, "read-1")] == [3, 4, 3]
    made = kept(project, run_id, "chunk-01")
    assert len(made["answers"]) == 10 and "carried" not in made
    assert all(each["stdout"] == {"n": 2} for each in made["answers"].values())


def test_no_more_than_two_sandboxes_are_ever_open_at_once(project, box, monkeypatch):
    path = edited(project, box)
    monkeypatch.setattr(sessions, "MAX_CASES", 10)
    box.most = 0
    meeting = threading.Barrier(2)

    def met(act):
        def with_another(root, command):
            meeting.wait(10)   # every checker, and every reader, works beside another
            return act(root, command)
        return with_another
    box.rounds += [met(checks("case-1.json")) for _ in TEN] + [met(reads())] * 6
    assert run(path, box)[1] == "passed"
    assert box.most == 2 and box.alive == set()


def test_the_checkers_cost_and_the_readers_cost_are_both_counted_in_the_run_s_limit(project, box):
    path = edited(project, box)   # the lane's limit is $2
    box.rounds += [checks("case-1.json", cost=0.15) for _ in TEN] + [reads(cost=0.3)] * 2
    run_id, result, _ = run(path, box)
    assert result == "passed"
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        assert sum(each.body.get("cost_usd") or 0 for each in ledger.events(run_id)
                   if each.kind == "stage_finished") == pytest.approx(2.1)
        text = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "$2.10" in text


def test_no_checker_starts_with_less_than_its_cap_left_of_the_run_s_limit(project, box):
    path = edited(project, box)
    box.rounds += [checks("case-1.json", cost=0.28) for _ in TEN] + [None, None]
    run_id, _, _ = run(path, box)
    ends = finished(project, run_id, "recheck-")
    assert "budget" in [each["output"].get("reason") for each in ends] and sum(each["cost_usd"] for each in ends) <= 2.0


def test_two_checkers_at_once_never_promise_more_than_is_left_of_the_run_s_limit():
    tally = Tally()
    first, second = SimpleNamespace(apart=True), SimpleNamespace(apart=True)
    assert tally.reserve(0.30, 0.50, first) and not tally.reserve(0.30, 0.50, second)
    tally.settle(0.05, first)   # it ended, and spent less than was kept for it
    assert tally.reserve(0.30, 0.50, second) and tally.settled == 0.05


def test_chunks_agreed_before_a_limit_ended_the_run_keep_their_answers_and_get_their_scenarios(project, box, monkeypatch):
    from test_agreement_scenarios import written
    path = edited(project, box, TEN[:4])
    monkeypatch.setattr(sessions, "MAX_CASES", 6)   # three cases a chunk: two chunks a session
    box.rounds += [checks("case-1.json") for _ in range(4)] + [reads(cost=0.95)] * 2
    made: list = []
    run_id, result, _ = agreement.start(lanes.load(path), "agree-tests", on_run=made.append,
                                        services=Services(sandboxes=box, forge=forge.Local()))
    assert result == "failed" and made == [run_id, "stubs-1"]
    done = [chunk for chunk in TEN[:4] if (project / "answers" / chunk / "latest").read_text().strip() == run_id]
    assert done == list(TEN[:2])
    assert agreement.waiting(lanes.load(path).agree["agree-tests"]) == list(TEN[2:4])
    names = {text.split("/", 1)[1].split(",")[0] for text in written(project).values()}
    assert run_id in names


def test_fuller_sessions_agree_the_same_answers_and_write_the_same_scenarios_as_a_run_for_each_chunk(project, box):
    from test_agreement_scenarios import written

    def bare() -> dict[str, str]:
        """Each scenario written, without the lines that name the runs it came from."""
        return {name: "\n".join(line for line in text.splitlines() if not line.startswith("#"))
                for name, text in written(project).items()}
    path = edited(project, box)
    lane = lanes.load(path).agree["agree-tests"]
    before = {chunk: (project / "answers" / chunk / "latest").read_text() for chunk in TEN}
    apart, together = {}, {}
    for chunk in TEN:
        box.rounds += [checks("case-1.json", "case-2.json")] + [reads({"case-2.json": OTHER})] * 2
        run_id, result, _ = control.start(path, "agree-tests", chunk,
                                          services=Services(sandboxes=box, forge=forge.Local()))
        assert result == "passed"
        apart[chunk] = kept(project, run_id, chunk)["answers"]
    first = bare()
    for chunk in TEN:   # back to where every chunk was stale
        (project / "answers" / chunk / "latest").write_text(before[chunk])
    assert agreement.waiting(lane) == list(TEN)
    box.rounds += [checks("case-1.json", "case-2.json") for _ in TEN]
    box.rounds += [reads({f"{chunk}/case-2.json": OTHER for chunk in TEN})] * 2
    opened = len(box.opened)
    run_id, result, _ = run(path, box)
    assert result == "passed" and len(box.opened) - opened == 12   # 30 when each chunk had a run of its own
    for chunk in TEN:
        together[chunk] = kept(project, run_id, chunk)["answers"]
    assert together == apart and bare() == first


def test_the_report_says_how_many_cases_each_session_held_and_what_its_readers_cost(project, box, monkeypatch):
    path = edited(project, box)
    monkeypatch.setattr(sessions, "MAX_CASES", 20)
    box.rounds += [checks("case-1.json") for _ in TEN] + [reads(cost=0.2)] * 2 + [reads(cost=0.1)] * 2
    run_id, _, _ = run(path, box)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    try:
        text = report.report_text(ledger.run(run_id), ledger.events(run_id))
    finally:
        ledger.close()
    assert "reader sessions, the readers of each counted together: 2 (20 cases, $0.40; 10 cases, $0.20)" in text
