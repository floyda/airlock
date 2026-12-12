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


def a_run(project):
    config = lanes.load(project / "lanes.yaml")
    writer = Ledger(project / ".airlock" / "ledger.db")
    run_id = writer.new_run("T-001", "toy", "sha256:00")
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    reader_ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    return config, writer, run_id, folder, reader_ledger


def read_all(reader, after=(0, -1), room=None, polls=200):
    got = []
    for _ in range(polls):
        made = reader.items_after(after, **({"room": room} if room else {}))
        for place, item in made:
            got.append(item)
            after = place
        if not made and not reader.behind:
            break
    return got, after


def test_actions_written_after_a_later_event_of_their_stage_are_still_given_in_their_place(project):
    config, writer, run_id, folder, reader_ledger = a_run(project)
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    writer.add(run_id, "sandbox_started", {"role": "worker", "name": "x"})   # as implement writes it, before any line
    (folder / "trajectory-2.jsonl").write_bytes(b"")
    reader = replay.Reader(config, reader_ledger, reader_ledger.run(run_id))
    first, after = read_all(reader)
    (folder / "trajectory-2.jsonl").write_bytes(line(1) + line(2))
    second, after = read_all(reader, after)
    assert [item["text"] for item in second if item["kind"] == "action"] == ["step 1", "step 2"]
    writer.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done"})
    writer.add(run_id, "run_closed", {})
    third, after = read_all(reader, after)
    assert first + second + third == replay.build(config, reader_ledger, reader_ledger.run(run_id))["items"]


def test_a_closed_run_whose_trajectory_is_longer_than_one_read_streams_all_of_its_export(project):
    config, writer, run_id, folder, reader_ledger = a_run(project)
    (folder / "trajectory-2.jsonl").write_bytes(b"".join(line(n % 60) for n in range(1, 81)))
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    writer.add(run_id, "sandbox_started", {"role": "worker"})
    writer.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done"})
    writer.add(run_id, "graph_result", {"result": "failed", "code": "graph"})
    writer.add(run_id, "run_closed", {})
    reader = replay.Reader(config, reader_ledger, reader_ledger.run(run_id))
    got, _ = read_all(reader, room=len(line(1)) * 9)
    assert got == replay.build(config, reader_ledger, reader_ledger.run(run_id))["items"]


def a_message(role, *blocks):
    return json.dumps({"type": role, "timestamp": "2026-12-11T10:00:01Z", "message": {"content": list(blocks)}}).encode() + b"\n"


def a_run_with_a_trajectory(project, trajectory: bytes):
    config, writer, run_id, folder, reader_ledger = a_run(project)
    (folder / "trajectory-2.jsonl").write_bytes(trajectory)
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    writer.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done"})
    writer.add(run_id, "run_closed", {})
    return config, reader_ledger, reader_ledger.run(run_id)


def test_an_export_gives_every_block_the_worker_wrote_and_never_a_word_of_a_command_s_output(project):
    trajectory = (a_message("assistant", {"type": "thinking", "thinking": ""}, {"type": "text", "text": "Reading."},
                            {"type": "tool_use", "name": "Bash", "input": {"command": "cat holdouts.txt"}})
                  + a_message("user", {"type": "tool_result", "content": "OUTPUT-MARKER\nSCN-secret expected 11.70\n"})
                  + a_message("user", {"type": "tool_result", "is_error": True, "content": "no such file"}))
    config, ledger, run = a_run_with_a_trajectory(project, trajectory)
    made = replay.build(config, ledger, run)
    assert [(each["tool"], each["text"]) for each in made["items"] if each["kind"] == "action"] == [
        ("thinks", ""), ("says", "Reading."), ("bash", "cat holdouts.txt"), ("done", "ok, 2 lines"),
        ("failed", "no such file")]
    assert "OUTPUT-MARKER" not in json.dumps(made) and "SCN-secret" not in json.dumps(made)


def test_an_export_with_the_credential_in_what_the_worker_said_is_withheld(project, tmp_path):
    from engine_helpers import LANES
    secret = "sk-made-up-0123456789"
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "key").write_text(secret + "\n")
    text = LANES.replace("    budgets:", f"    credential: {{kind: api_key, file: {tmp_path / 'keys' / 'key'}}}\n    budgets:")
    (project / "lanes.yaml").write_text(text.replace("model: test-model", "model: claude-haiku-5-5"))
    config, ledger, run = a_run_with_a_trajectory(project, a_message("assistant", {"type": "text", "text": f"The key is {secret}."}))
    out = tmp_path / "run.json"
    import pytest
    with pytest.raises(replay.ExportError) as caught:
        replay.write(lanes.load(project / "lanes.yaml"), ledger, run, out, html=False)
    assert "withheld" in str(caught.value) and secret not in str(caught.value) and not out.exists()
