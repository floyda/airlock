"""replay.Reader: a run read a piece at a time as it is written, giving exactly what one export of it gives."""
import json

from airlock_engine import lanes, replay
from airlock_engine.ledger import Ledger


def line(n: int) -> bytes:
    return json.dumps({"type": "assistant", "timestamp": f"2026-12-11T10:00:{n:02d}Z", "message": {
        "content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"step {n}"}}]}}).encode() + b"\n"


def test_a_worker_stage_being_written_gives_its_actions_so_far_and_the_rest_next_time(project):
    config = lanes.load(project / "lanes.yaml")
    writer = Ledger(project / ".airlock" / "ledger.db")
    run_id = writer.new_run("T-001", "toy", "sha256:00")
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    trajectory = folder / "trajectory-2.jsonl"
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": trajectory.name})
    whole_third = line(3)
    trajectory.write_bytes(line(1) + line(2) + whole_third[:20])
    reader_ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    reader = replay.Reader(config, reader_ledger, reader_ledger.run(run_id))

    first = reader.items_after((0, -1))
    assert [item["text"] for _, item in first if item["kind"] == "action"] == ["step 1", "step 2"]
    with trajectory.open("ab") as handle:
        handle.write(whole_third[20:] + line(4))
    writer.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "cost_usd": 0.1})
    writer.add(run_id, "graph_result", {"result": "failed", "code": "graph"})
    writer.add(run_id, "run_closed", {})
    second = reader.items_after(first[-1][0])
    assert [item["text"] for _, item in second if item["kind"] == "action"] == ["step 3", "step 4"]
    assert [item["kind"] for _, item in second][-3:] == ["stage_finished", "result", "run_closed"]
    assert reader.items_after(second[-1][0]) == []
    assert [item for _, item in first + second] == replay.build(config, reader_ledger, reader_ledger.run(run_id))["items"]


def test_the_reader_reads_no_more_of_a_trajectory_in_one_go_than_it_is_given_room_for(project):
    config = lanes.load(project / "lanes.yaml")
    writer = Ledger(project / ".airlock" / "ledger.db")
    run_id = writer.new_run("T-001", "toy", "sha256:00")
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    (folder / "trajectory-2.jsonl").write_bytes(b"".join(line(n) for n in range(1, 41)))
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    reader_ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    reader = replay.Reader(config, reader_ledger, reader_ledger.run(run_id))
    got, after, polls = [], (0, -1), 0
    while polls < 50:
        made = reader.items_after(after, room=len(line(1)) * 7)
        polls += 1
        for place, item in made:
            got.append(item)
            after = place
        if not reader.behind:
            break
    assert polls >= 6 and [item["text"] for item in got if item["kind"] == "action"] == \
        [f"step {n}" for n in range(1, 41)]
