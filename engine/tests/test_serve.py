"""`airlock serve`: every run in a browser on this machine only, read-only, with nothing in an answer that an export
may not hold."""
import http.client
import json
import shutil
import socket
import threading

import pytest

from airlock_engine import cli, forge, lanes, replay, serve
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
    assert cli.main(["run", "--lanes", str(project / "lanes.yaml"), "--lane", "toy", "--quiet"]) == 0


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
                          "running"}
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
