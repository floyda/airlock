"""`airlock serve`: every run in a browser on this machine only, read-only, with nothing in an answer that an export
may not hold."""
import http.client
import json
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from airlock_engine import cli, forge, lanes, person, replay, serve
from airlock_engine.context import Services
from airlock_engine.ledger import Ledger
from engine_helpers import LANES, FakeSandboxes, commits

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    box = FakeSandboxes(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    return box


def a_run_that_repairs_once(project, box):
    box.rounds += [commits("thing.py"), commits("thing.py", "fixed")]
    box.cards += [HALF, MET]
    assert cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--once", "--quiet"]) == 0


@pytest.fixture
def started():
    """Start a server over the lane files given, on a free port; stopped at the end of the test."""
    made = []

    def start(*files):
        server = serve.make([lanes.load(each) for each in files], port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        made.append(server)
        return server.server_address[1]
    yield start
    for server in made:
        server.shutdown()
        server.server_close()


def ask(port, path, *, method="GET", host="default", hosts=None, body=None):
    """One request, with the Host header exactly as given: "default" is 127.0.0.1 with the port, None is none."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for each in hosts if hosts is not None else ([f"127.0.0.1:{port}"] if host == "default" else
                                                  [] if host is None else [host]):
        conn.putheader("Host", each)
    if body is not None:
        conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    answer = conn.getresponse()
    data = answer.read()
    conn.close()
    return answer.status, dict(answer.getheaders()), data


def test_it_listens_on_127_0_0_1_only(project, started):
    port = started(project / "lanes.yaml")
    with pytest.raises(OSError):
        socket.create_connection(("::1", port), timeout=2).close()
    assert ask(port, "/runs")[0] == 200


def test_a_foreign_missing_or_odd_host_gets_403_and_nothing_else(project, started):
    port = started(project / "lanes.yaml")
    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", "localhost", f"LOCALHOST:{port}",
                 f"localhost.:{port}", f"[::1]:{port}", f"127.0.0.1:{port + 1}", f"127.0.0.1:{port} ",
                 f"0.0.0.0:{port}", f"127.1:{port}", None):
        status, _, data = ask(port, "/runs", host=host)
        assert status == 403 and b"runs" not in data, host
    assert ask(port, "/runs", hosts=[f"127.0.0.1:{port}", "evil.example"])[0] == 403
    assert ask(port, "/runs", host=f"localhost:{port}")[0] == 200


def test_no_answer_has_a_cors_header(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    for path, host in (("/", "default"), ("/runs", "default"), ("/runs/T-001-1", "default"), ("/nothing", "default"),
                       ("/runs", "evil.example")):
        _, headers, _ = ask(port, path, host=host)
        assert not [name for name in headers if name.lower().startswith("access-control-")], path


def test_anything_but_get_gets_405_and_changes_nothing(project, box, started):
    a_run_that_repairs_once(project, box)
    before = (project / ".airlock" / "ledger.db").read_bytes()
    port = started(project / "lanes.yaml")
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        status, headers, _ = ask(port, "/runs/T-001-1", method=method, body=b"{}")
        assert status == 405 and headers.get("Allow") == "GET", method
    assert (project / ".airlock" / "ledger.db").read_bytes() == before


def test_an_unknown_address_or_a_run_id_that_could_be_a_path_gets_404(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    for path in ("/nothing", "/runs/", "/runs/T-009-1", "/runs/T-001-1/../../ledger.db", "/runs/..",
                 "/runs/%2E%2E", "/runs/T-001-1%2F..", "/runs/T-001-1%00", "/runs/.airlock", "/ledger.db",
                 "/runs/T-001-1/trajectory-2.jsonl", "/runs/T-001-1/"):
        assert ask(port, path)[0] == 404, path


def test_an_answer_holding_the_lane_s_credential_is_refused_with_words_that_name_none_of_it(
        project, box, started, tmp_path):
    secret = "sk-made-up-0123456789"
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "key").write_text(secret + "\n")
    text = LANES.replace("    budgets:", f"    credential: {{kind: api_key, file: {tmp_path / 'keys' / 'key'}}}\n    budgets:")
    (project / "lanes.yaml").write_text(text.replace("model: test-model", "model: claude-haiku-5-5"))
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    assert ask(port, "/runs/T-001-1")[0] == 200
    ticket = project / "tickets" / "T-001.md"
    ticket.write_text(ticket.read_text().replace("Write the thing", f"Write the thing {secret}", 1))
    for path in ("/runs", "/runs/T-001-1"):
        status, _, data = ask(port, path)
        assert status == 500 and b"withheld" in data and secret.encode() not in data and b"sk-" not in data, path


def test_runs_lists_the_runs_of_two_lane_files(project, box, started, tmp_path):
    other = tmp_path / "other"
    shutil.copytree(project, other)
    a_run_that_repairs_once(project, box)
    writer = Ledger(other / ".airlock" / "ledger.db")
    writer.new_run("T-001", "toy", "sha256:00")
    writer.new_run("T-001", "toy", "sha256:00")
    writer.close()
    port = started(project / "lanes.yaml", other / "lanes.yaml")
    status, headers, data = ask(port, "/runs")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    runs = json.loads(data)["runs"]
    assert [(each["id"], each["state"]) for each in runs] == [("T-001-1", "passed"), ("T-001-1", "stopped"),
                                                              ("T-001-2", "stopped")]
    first = runs[0]
    assert set(first) == {"id", "ticket", "title", "lane", "state", "stage", "cost_usd", "pull_request", "started",
                          "running", "kind", "judged"}
    assert first["title"] == "Write the thing" and first["running"] is False and first["stage"] == "deliver"


def test_two_lane_files_sharing_a_folder_show_each_run_once(project, box, started):
    a_run_that_repairs_once(project, box)
    (project / "more.yaml").write_text((project / "lanes.yaml").read_text())
    port = started(project / "lanes.yaml", project / "more.yaml")
    assert [each["id"] for each in json.loads(ask(port, "/runs")[2])["runs"]] == ["T-001-1"]


def test_a_run_s_address_answers_what_airlock_export_writes(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    status, _, data = ask(port, "/runs/T-001-1")
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    assert status == 200 and json.loads(data) == json.loads(json.dumps(replay.build(config, ledger, ledger.run("T-001-1"))))


def test_the_page_is_the_replay_page_with_its_slot_empty_and_live_mode_on(project, started):
    port = started(project / "lanes.yaml")
    status, headers, data = ask(port, "/")
    page = replay.PAGE.read_text(encoding="utf-8")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert data.decode() == page.replace(serve.MODE, serve.LIVE) and replay.SLOT in data.decode()
    assert serve.MODE in page and serve.LIVE not in page


def test_serve_says_where_it_is_and_ends_quietly_on_ctrl_c(project, capsys, monkeypatch):
    def interrupted(self, *args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(serve.Server, "serve_forever", interrupted)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert cli.main(["serve", "--lanes", str(project / "lanes.yaml"), "--port", str(free)]) == 0
    out = capsys.readouterr()
    assert out.out == f"serving on http://127.0.0.1:{free}/\n" and out.err == ""


def test_a_port_in_use_is_one_plain_message_and_status_2(project, capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert cli.main(["serve", "--lanes", str(project / "lanes.yaml"), "--port", str(port)]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and f"port {port}" in err


def follow(port, run_id, *, after=None, last_id=None, limit=30.0):
    """Follow a run's stream to its `closed`; gives the (id, item) pairs and the events' names in order."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=limit)
    path = f"/runs/{run_id}/items" + (f"?after={after}" if after is not None else "")
    headers = {"Host": f"127.0.0.1:{port}", **({"Last-Event-ID": last_id} if last_id else {})}
    conn.request("GET", path, headers=headers)
    answer = conn.getresponse()
    assert answer.status == 200 and answer.getheader("Content-Type").startswith("text/event-stream")
    got, names, block = [], [], {}
    while True:
        raw = answer.fp.readline()
        if not raw:
            break
        text = raw.decode().rstrip("\n")
        if text:
            if not text.startswith(":"):
                key, _, value = text.partition(": ")
                block[key] = value
            continue
        if block:
            names.append(block.get("event", "message"))
            if "event" not in block:
                got.append((block["id"], json.loads(block["data"])))
            if block.get("event") == "closed":
                break
        block = {}
    conn.close()
    return got, names


def trajectory_line(n):
    return json.dumps({"type": "assistant", "timestamp": f"2026-12-11T10:00:{n:02d}Z", "message": {
        "content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"step {n}"}}]}}) + "\n"


def a_run_being_written(project):
    """A run that has started and whose worker is at work: the writer and how to carry it on to its close."""
    writer = Ledger(project / ".airlock" / "ledger.db")
    run_id = writer.new_run("T-001", "toy", "sha256:00")
    folder = project / ".airlock" / "runs" / run_id
    folder.mkdir(parents=True)
    writer.add(run_id, "run_started", {"ticket": "T-001", "lane": "toy", "resumed": False})
    writer.add(run_id, "stage_started", {"stage": "implement", "iteration": 1, "trajectory": "trajectory-2.jsonl"})
    trajectory = folder / "trajectory-2.jsonl"
    trajectory.write_text("")

    def carry_on(pause=0.02):
        for n in range(1, 6):
            with trajectory.open("a") as handle:
                handle.write(trajectory_line(n))
            threading.Event().wait(pause)
        writer.add(run_id, "stage_finished", {"stage": "implement", "iteration": 1, "signal": "done", "cost_usd": 0.2})
        threading.Event().wait(pause)
        writer.add(run_id, "graph_result", {"result": "failed", "code": "graph"})
        writer.add(run_id, "run_closed", {})
    return writer, run_id, carry_on


def whole(project, run_id):
    config = lanes.load(project / "lanes.yaml")
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    return json.loads(json.dumps(replay.build(config, ledger, ledger.run(run_id))["items"]))


@pytest.fixture
def fast(started, monkeypatch):
    monkeypatch.setattr(serve, "POLL_S", 0.05)
    monkeypatch.setattr(serve, "KEEP_S", 0.2)
    return started


def test_a_client_following_a_run_as_it_is_written_gets_every_item_once_in_order_then_closed(project, fast):
    writer, run_id, carry_on = a_run_being_written(project)
    port = fast(project / "lanes.yaml")
    result = {}
    reading = threading.Thread(target=lambda: result.update(zip(("got", "names"), follow(port, run_id))))
    reading.start()
    threading.Event().wait(0.3)
    carry_on()
    reading.join(30)
    got, names = result["got"], result["names"]
    assert [item for _, item in got] == whole(project, run_id)
    assert got[0][1]["kind"] == "run_started" and got[-1][1]["kind"] == "run_closed"
    assert [item["text"] for _, item in got if item["kind"] == "action"] == [f"step {n}" for n in range(1, 6)]
    assert len({place for place, _ in got}) == len(got) and names[-1] == "closed"


def test_a_client_that_reconnects_gets_only_what_it_missed(project, fast):
    writer, run_id, carry_on = a_run_being_written(project)
    carry_on(pause=0)
    port = fast(project / "lanes.yaml")
    everything, _ = follow(port, run_id)
    for cut in (1, 3, len(everything) - 1):
        place = everything[cut - 1][0]
        assert follow(port, run_id, after=place)[0] == everything[cut:]
        assert follow(port, run_id, last_id=place)[0] == everything[cut:]
    assert follow(port, run_id, after=everything[-1][0])[0] == []
    assert follow(port, run_id, after="2")[0] == [each for each in everything if int(each[0].split(".")[0]) > 2]
    for odd in ("x", "-1", "1.2.3", "1e3", "%31"):
        assert ask(port, f"/runs/{run_id}/items?after={odd}")[0] == 400, odd


def test_a_quiet_stream_sends_a_comment_now_and_then_so_it_stays_open(project, fast):
    writer, run_id, carry_on = a_run_being_written(project)
    port = fast(project / "lanes.yaml")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", f"/runs/{run_id}/items", headers={"Host": f"127.0.0.1:{port}"})
    answer = conn.getresponse()
    lines = [answer.fp.readline() for _ in range(12)]
    conn.close()
    assert b": still here\n" in lines


def open_stream(port, run_id):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", f"/runs/{run_id}/items", headers={"Host": f"127.0.0.1:{port}"})
    return conn, conn.getresponse()


# The writer as airlock run is: a process of its own. It is told never to wait for a lock (busy_timeout 0), so a
# reader that held it up even once would make an add fail outright. That is the promise, and it is checked without a
# clock: how long an add takes on a busy machine is not the server's doing.
WRITER = """
import json, sqlite3, sys, time
from pathlib import Path
from airlock_engine.ledger import Ledger
writer = Ledger(Path(sys.argv[1]))
writer._db.execute("PRAGMA busy_timeout=0")
locked = written = 0
for n in range(200):
    try:
        writer.add(sys.argv[2], "sandbox_started", {"role": "worker", "n": n})
        written += 1
    except sqlite3.OperationalError:
        locked += 1
    time.sleep(0.002)
print(json.dumps({"written": written, "locked": locked}))
"""


def test_sixteen_clients_on_one_run_never_hold_up_its_writer_and_a_seventeenth_is_refused(project, fast):
    writer, run_id, carry_on = a_run_being_written(project)
    writer.close()
    port = fast(project / "lanes.yaml")
    opened = [open_stream(port, run_id) for _ in range(16)]
    assert all(answer.status == 200 for _, answer in opened)
    stop = threading.Event()
    seen = [0] * len(opened)

    def drain(index, answer):
        while not stop.is_set() and (line := answer.fp.readline()):
            seen[index] += line.startswith(b"data: ")
    readers = [threading.Thread(target=drain, args=(index, answer), daemon=True)
               for index, (_, answer) in enumerate(opened)]
    for each in readers:
        each.start()
    conn, answer = open_stream(port, run_id)
    status, data = answer.status, answer.read(200) if answer.status != 200 else b""
    conn.close()
    assert status == 503 and b"16 streams" in data
    ran = subprocess.run([sys.executable, "-c", WRITER, str(project / ".airlock" / "ledger.db"), run_id],
                         capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout) == {"written": 200, "locked": 0}
    stop.set()
    for conn, _ in opened:
        conn.close()
    assert min(seen) >= 1 and all(each.is_alive() or seen[i] for i, each in enumerate(readers))   # all were served


def test_a_stream_whose_client_has_gone_gives_its_place_back_within_a_couple_of_polls(project, started, monkeypatch):
    monkeypatch.setattr(serve, "POLL_S", 0.05)   # the comment line stays at its 15 seconds: it must not be the cue
    writer, run_id, carry_on = a_run_being_written(project)
    port = started(project / "lanes.yaml")
    opened = [open_stream(port, run_id) for _ in range(16)]
    for conn, answer in opened:
        answer.close()
        conn.close()
    deadline = time.monotonic() + 3
    while True:
        conn, answer = open_stream(port, run_id)
        status = answer.status
        conn.close()
        if status == 200 or time.monotonic() > deadline:
            break
        threading.Event().wait(0.1)
    assert status == 200


def raw(port, data):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(data)
        got = b""
        while chunk := sock.recv(4096):
            got += chunk
    return got


def test_a_request_it_cannot_read_gets_one_plain_line_that_echoes_nothing_of_it(project, started):
    port = started(project / "lanes.yaml")
    for data in (b"GET /runs\r\n\r\n", b"GET /runs HTTP/9.9<marker>\r\nHost: 127.0.0.1\r\n\r\n",
                 b"BREW /<marker> HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                 b"GET /runs HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX: " % port + b"a" * 70000 + b"\r\n\r\n"):
        answer = raw(port, data)
        assert b"<marker>" not in answer and b"<html" not in answer.lower() and b'"runs"' not in answer, data[:40]
    assert ask(port, "/runs")[0] == 200


def test_a_lane_added_to_the_lane_file_while_the_server_runs_is_shown_without_a_restart(project, box, started):
    port = started(project / "lanes.yaml")
    assert json.loads(ask(port, "/runs")[2])["runs"] == []
    text = (project / "lanes.yaml").read_text()
    renamed = text.replace("\n  toy:\n", "\n  later:\n", 1)
    assert renamed != text
    (project / "lanes.yaml").write_text(renamed)
    writer = Ledger(project / ".airlock" / "ledger.db")
    writer.new_run("T-001", "later", "sha256:00")
    writer.close()
    assert [each["lane"] for each in json.loads(ask(port, "/runs")[2])["runs"]] == ["later"]


def test_a_lane_file_that_no_longer_loads_is_kept_as_it_was_last_read(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    (project / "lanes.yaml").write_text("lanes: [not, a, lane, file\n")
    assert [each["id"] for each in json.loads(ask(port, "/runs")[2])["runs"]] == ["T-001-1"]


def test_spend_gives_the_last_7_days_by_stage_and_model_as_airlock_spend_prints_it(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    status, headers, data = ask(port, "/spend")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    said = json.loads(data)
    (row,) = said["rows"]
    assert said["days"] == 7 and (row["stage"], row["model"], row["sessions"]) == ("implement", "test-model", 1)
    assert set(row) == {"stage", "model", "sessions", "cost_usd", "hit", "writes_share", "hour_share", "output",
                        "tool_calls", "failed", "unknown", "reminders"}
    assert row["output"] == 400 and row["tool_calls"] == 2


def test_spending_gives_the_model_calls_of_the_stages_at_work_by_price_and_the_meter_s_day(project, started, monkeypatch):
    writer, run_id, carry_on = a_run_being_written(project)
    writer.add(run_id, "model_call", {"stage": "implement", "iteration": 1, "session": "SESSION-MARKER",
                                      "model": "claude-sonnet-5-5", "input": 0, "cache_read": 1_000_000})
    monkeypatch.setattr(serve.Site, "_metered", lambda self: (
        {"usd_per_hour": 12.0, "limit_usd_per_hour": 40.0}, {"usd": 30.5, "limit_usd": 100.0}))
    port = started(project / "lanes.yaml")
    status, headers, data = ask(port, f"/runs/{run_id}/spending")
    said = json.loads(data)
    assert status == 200 and headers["Content-Type"].startswith("application/json") and b"MARKER" not in data
    (at_work,) = said["working"]
    assert at_work["stage"] == "implement" and len(at_work["calls"]) == 1 and at_work["calls"][0][1] > 0
    assert said["day"] == {"usd": 30.5, "limit_usd": 100.0} and said["burn"]["usd_per_hour"] == 12.0
    carry_on(0)
    writer.close()
    assert json.loads(ask(port, f"/runs/{run_id}/spending")[2])["working"] == []
    assert ask(port, "/runs/T-999-1/spending")[0] == 404


def test_spending_gives_no_day_for_a_lane_that_no_meter_counts(project, box, started):
    a_run_that_repairs_once(project, box)
    said = json.loads(ask(started(project / "lanes.yaml"), "/runs/T-001-1/spending")[2])
    assert said == {"working": [], "day": None, "burn": None}


def test_runs_gives_each_by_person_criterion_s_latest_verdict_and_whether_the_base_branch_moved_since(
        project, box, started):
    from test_person_verdicts import OLDER, by_person
    config = by_person(project)
    a_run_that_repairs_once(project, box)
    person.record(config, "toy", "AC-04", "met", "seems to  play\nalright", commit=OLDER, identity=lambda: "Andy")
    port = started(project / "lanes.yaml")
    people = json.loads(ask(port, "/runs")[2])["people"]
    assert [(each["criterion"], each["verdict"]) for each in people] == [("AC-04", "met"), ("AC-05", None)]
    judged = people[0]
    assert judged["commit"] == OLDER[:12] and judged["by"] == "Andy" and judged["line"] == "seems to play alright"
    assert judged["moved"] is True and judged["lane"] == "toy"


def test_runs_gives_no_people_for_a_lane_whose_hidden_tests_list_none_by_person(project, box, started):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    assert json.loads(ask(port, "/runs")[2])["people"] == []


def test_a_broken_chain_is_told_with_the_list_of_runs_and_with_each_run(project, box, started, monkeypatch):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    assert json.loads(ask(port, "/runs")[2])["broken"] == []
    made = json.loads(ask(port, "/runs/T-001-1")[2])["ledger"]
    assert made["intact"] is True and made["head"].startswith("sha256:")
    ledger = Ledger(project / ".airlock" / "ledger.db")
    ledger.add("T-001-1", "note", {})
    ledger._db.execute("UPDATE events SET body = '{\"x\": 1}' WHERE kind = 'note'")
    seq = ledger.next_seq("T-001-1") - 1
    ledger.close()
    said = [{"lanes": ["toy"], "problem": f"event {seq} of T-001-1 was changed"}]
    assert json.loads(ask(port, "/runs")[2])["broken"] == said   # a new link is walked at the next request
    assert json.loads(ask(port, "/runs/T-001-1")[2])["ledger"]["intact"] is False


def test_a_change_under_an_older_link_shows_once_the_dashboard_walks_the_whole_chain_again(
        project, box, started, monkeypatch):
    a_run_that_repairs_once(project, box)
    port = started(project / "lanes.yaml")
    assert json.loads(ask(port, "/runs")[2])["broken"] == []
    ledger = Ledger(project / ".airlock" / "ledger.db")
    ledger._db.execute("UPDATE runs SET created_at = '2026-01-01T00:00:00+00:00'")
    ledger.close()
    assert json.loads(ask(port, "/runs")[2])["broken"] == []
    monkeypatch.setattr(serve, "WHOLE_S", 0)
    assert json.loads(ask(port, "/runs")[2])["broken"][0]["problem"] == "run T-001-1 was changed"
