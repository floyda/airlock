"""`airlock export`: one file that tells a run's story, written only where it is told, never over a file, and never
holding the lane's credential."""
import json

import pytest

from airlock_engine import cli, forge, replay
from airlock_engine.context import Services
from engine_helpers import LANES, FakeSandboxes, commits

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    box = FakeSandboxes(tmp_path / "sandboxes")
    monkeypatch.setattr(cli, "SERVICES", Services(sandboxes=box, forge=forge.Local(sleep=lambda seconds: None)))
    return box


@pytest.fixture
def airlock(project, capsys):
    def call(command: str, *args: str) -> tuple[int, str, str]:
        code = cli.main([command, "--lanes", str(project / "lanes.yaml"), *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


def a_run_that_repairs_once(airlock, box):
    box.rounds += [commits("thing.py"), commits("thing.py", "fixed")]
    box.cards += [HALF, MET]
    assert airlock("run", "--lane", "toy", "--once", "--quiet")[0] == 0


def every_file(folder):
    """Each run file's bytes. SQLite's own shared-memory and write-ahead files are left out: a reader may make them."""
    return {path: path.read_bytes() for path in sorted(folder.rglob("*"))
            if path.is_file() and not path.name.endswith(("-shm", "-wal"))}


def test_export_writes_the_run_s_story_as_json_and_changes_nothing_of_the_run(airlock, box, project, tmp_path):
    a_run_that_repairs_once(airlock, box)
    before = every_file(project / ".airlock")
    out = tmp_path / "out" / "run.json"
    out.parent.mkdir()
    code, said, err = airlock("export", "T-001-1", "--out", str(out))
    assert (code, err) == (0, "") and said == f"wrote {out}\n"
    made = json.loads(out.read_text())
    assert made["schema"] == 1 and made["run"]["id"] == "T-001-1" and made["run"]["title"] == "Write the thing"
    assert made["run"]["body"].startswith("Write the thing described in") and made["run"]["result"] == "passed"
    assert made["graph"][0] == {"stage": "intake"}
    tested = [each["failing_all"] for each in made["items"] if each.get("stage") == "filter"
              and each["kind"] == "stage_finished"]
    assert len(tested) == 2 and tested[0] > tested[-1]
    assert "SCN-secret" not in out.read_text() and "expected 11.70" not in out.read_text()   # the scorecard's
    assert any(each["kind"] == "action" for each in made["items"])
    assert made["totals"]["iterations"] == 2
    assert every_file(project / ".airlock") == before


def test_export_with_html_writes_the_page_with_the_run_inside_it(airlock, box, tmp_path):
    a_run_that_repairs_once(airlock, box)
    out = tmp_path / "run.html"
    assert airlock("export", "--out", str(out), "--html")[0] == 0
    text = out.read_text()
    assert text.count('<script type="application/json" id="run">') == 1 and '"T-001-1"' in text


def test_the_page_s_data_cannot_end_its_script_element():
    made = {"run": {"title": "</script><script>alert(1)</script> & <!--  "}}
    text = replay.page(made)
    data = text.split('<script type="application/json" id="run">')[1].split("</script>")[0]
    assert "<" not in data and ">" not in data and "&" not in data and " " not in data
    assert json.loads(data) == made


def test_export_never_writes_over_a_file_or_among_the_run_records_the_tests_or_the_tickets(airlock, box, project):
    a_run_that_repairs_once(airlock, box)
    (project / "taken.json").write_text("mine")
    for where, says in ((project / "taken.json", "already there"),
                        (project / ".airlock" / "x.json", "run records"),
                        (project / "holdouts" / "x.json", "hidden tests"),
                        (project / "tickets" / "x.json", "tickets folder"),
                        (project / "spec" / "x.json", "spec folder")):
        code, out, err = airlock("export", "--out", str(where))
        assert code == 2 and says in err and out == "", where
    assert (project / "taken.json").read_text() == "mine"
    assert not (project / "holdouts" / "x.json").exists() and not (project / "tickets" / "x.json").exists()


def test_an_export_holding_the_lane_s_credential_is_withheld_and_the_message_names_none_of_it(
        airlock, box, project, tmp_path):
    secret = "sk-made-up-0123456789"
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys" / "key").write_text(secret + "\n")
    text = LANES.replace("    budgets:", f"    credential: {{kind: api_key, file: {tmp_path / 'keys' / 'key'}}}\n    budgets:")
    (project / "lanes.yaml").write_text(text.replace("model: test-model", "model: claude-haiku-5-5"))
    a_run_that_repairs_once(airlock, box)
    ticket = project / "tickets" / "T-001.md"
    ticket.write_text(ticket.read_text() + f"\nThe key is {secret}.\n")
    out = tmp_path / "run.json"
    code, said, err = airlock("export", "--out", str(out))
    assert code == 2 and "withheld" in err and secret not in err + said
    assert not out.exists()


def test_export_says_so_plainly_when_there_is_no_run(airlock, tmp_path):
    code, out, err = airlock("export", "--out", str(tmp_path / "x.json"))
    assert code == 2 and "there are no runs yet" in err
    code, out, err = airlock("export", "T-009-1", "--out", str(tmp_path / "x.json"))
    assert code == 2 and "there is no run T-009-1" in err
