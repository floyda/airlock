"""A reader's sandbox: the spec, a chunk's cases and the answer format, an empty answers folder, and no repository."""
import pytest

from airlock_sandbox import openshell, session
from airlock_sandbox.openshell import SandboxError
from test_launcher import FakeSandboxes, fake  # noqa: F401  (the fixture)


def open_reader(tmp_path, **over):
    (tmp_path / "answer.schema.json").write_text("{}")
    args = dict(spec=tmp_path / "spec", cases=tmp_path / "cases", answer_format=tmp_path / "answer.schema.json")
    return session.open_reader(**(args | over))


def test_a_reader_s_sandbox_holds_the_spec_the_cases_and_the_format_and_no_repository(fake, tmp_path):
    started: list[str] = []
    sb = open_reader(tmp_path, on_start=started.append)
    assert started == [sb.name] and sb.name in fake.alive
    assert [e for e in fake.log if e[0] in ("create", "push", "file")] == [
        ("create", "airlock-reader", "worker.yaml", [], []), ("push", "/sandbox/spec"), ("push", "/sandbox/cases"),
        ("file", "/sandbox/answer.schema.json")]
    made = [text for kind, text in (e[:2] for e in fake.log if e[0] == "exec") if "/sandbox/answers" in text]
    assert made and all("/sandbox/repo" not in text for kind, text in (e[:2] for e in fake.log if e[0] == "exec"))
    sb.close()
    assert fake.alive == set()


def test_a_reader_s_command_runs_in_the_sandbox_folder_and_a_worker_s_in_its_repository(fake, tmp_path):
    reader = open_reader(tmp_path)
    reader.run(["claude", "-p", "read"])
    worker = session.open_worker(repo=tmp_path / "repo", spec=tmp_path / "spec")
    worker.run(["claude", "-p", "work"])
    ran = [e[1] for e in fake.log if e[0] == "exec" and "/tmp/airlock-run.pid" in e[1] and "nohup" not in e[1]]
    assert len(ran) == 2
    assert "cd /sandbox &&" in ran[0] and "/sandbox/repo" not in ran[0]
    assert "cd /sandbox/repo &&" in ran[1]
    reader.close()
    worker.close()


def test_a_reader_has_the_worker_s_supervisor_and_its_credential_goes_to_a_provider(fake, tmp_path):
    sb = open_reader(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert ("provider", "airlock-model", "airlock-model.json", {"CLAUDE_CODE_OAUTH_TOKEN": "tok-12345"}) in fake.log
    assert ("create", "airlock-reader", "worker.yaml", [], ["airlock-model"]) in fake.log
    assert len([e for e in fake.log if e[0] == "exec" and "nohup" in e[1]]) == 1
    sb.close()


def test_a_failure_while_opening_a_reader_deletes_its_sandbox(fake, tmp_path, monkeypatch):
    def broken(name, local, dest):
        raise SandboxError("upload failed tok-12345")

    monkeypatch.setattr(session.transfer, "push_dir", broken)
    with pytest.raises(SandboxError) as caught:
        open_reader(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    assert "tok-12345" not in str(caught.value) and fake.alive == set()


def test_one_answer_comes_out_through_the_byte_limit_and_an_error_never_carries_the_secret(fake, tmp_path, monkeypatch):
    sb = open_reader(tmp_path, credential=session.Credential("subscription", "tok-12345"))
    asked: list[tuple] = []

    def capped(name, remote, local, *, limit):
        asked.append((name, remote, limit))
        if remote.endswith("big.json"):
            raise openshell.OverLimit("over")
        if remote.endswith("gone.json"):
            raise SandboxError("no such file tok-12345")
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"{}")

    monkeypatch.setattr(session.transfer, "pull_capped", capped)
    sb.pull_capped("/sandbox/answers/a.json", tmp_path / "out" / "a.json", limit=65536)
    assert (tmp_path / "out" / "a.json").read_bytes() == b"{}" and asked == [(sb.name, "/sandbox/answers/a.json", 65536)]
    with pytest.raises(openshell.OverLimit):
        sb.pull_capped("/sandbox/answers/big.json", tmp_path / "out" / "big.json", limit=65536)
    with pytest.raises(SandboxError) as caught:
        sb.pull_capped("/sandbox/answers/gone.json", tmp_path / "out" / "gone.json", limit=65536)
    assert "tok-12345" not in str(caught.value)
    sb.close()


def test_the_case_writer_s_sandbox_holds_the_spec_the_cases_the_shape_and_what_is_wanted_and_nothing_else(fake, tmp_path):
    (tmp_path / "case.schema.json").write_text("{}")
    (tmp_path / "wanted.json").write_text("{}")
    started: list[str] = []
    sb = session.open_writer(spec=tmp_path / "spec", cases=tmp_path / "cases", shape=tmp_path / "case.schema.json",
                             wanted=tmp_path / "wanted.json", on_start=started.append)
    assert started == [sb.name] and sb.name.startswith("airlock-cases-")
    assert [e for e in fake.log if e[0] in ("create", "push", "file")] == [
        ("create", "airlock-cases", "worker.yaml", [], []), ("push", "/sandbox/spec"), ("push", "/sandbox/cases"),
        ("file", "/sandbox/case.schema.json"), ("file", "/sandbox/wanted.json")]
    ran = [text for kind, text in (e[:2] for e in fake.log if e[0] == "exec")]
    assert any("/sandbox/new" in text for text in ran)
    assert all("/sandbox/repo" not in text and "/sandbox/answers" not in text for text in ran)
    sb.close()
    assert fake.alive == set()


def test_the_explainers_sandbox_holds_the_spec_the_format_and_the_cases_that_did_not_agree_and_nothing_else(fake, tmp_path):
    (tmp_path / "answer.schema.json").write_text("{}")
    started: list[str] = []
    sb = session.open_explainer(spec=tmp_path / "spec", disagreements=tmp_path / "disagreements",
                                answer_format=tmp_path / "answer.schema.json", on_start=started.append)
    assert started == [sb.name] and sb.name.startswith("airlock-why-")
    assert [e for e in fake.log if e[0] in ("create", "push", "file")] == [
        ("create", "airlock-why", "worker.yaml", [], []), ("push", "/sandbox/spec"),
        ("push", "/sandbox/disagreements"), ("file", "/sandbox/answer.schema.json")]
    ran = [text for kind, text in (e[:2] for e in fake.log if e[0] == "exec")]
    assert all("/sandbox/repo" not in text and "/sandbox/cases" not in text and "/sandbox/answers" not in text
               for text in ran)
    sb.close()
    assert fake.alive == set()


def test_the_checker_s_sandbox_holds_the_change_to_the_answer_format_and_the_format_when_it_has_changed(fake, tmp_path):
    (tmp_path / "answer.schema.json").write_text("{}\n")
    sb = session.open_checker(spec=tmp_path / "spec", cases=tmp_path / "cases", change=tmp_path / "change",
                              format_change=tmp_path / "format-change", answer_format=tmp_path / "answer.schema.json")
    assert [e[1] for e in fake.log if e[0] in ("push", "file")] == [
        "/sandbox/spec", "/sandbox/cases", "/sandbox/change", "/sandbox/format-change", "/sandbox/answer.schema.json"]
    sb.close()


def test_the_checker_s_sandbox_holds_the_spec_the_cases_and_the_change_and_nothing_else(fake, tmp_path):
    started: list[str] = []
    sb = session.open_checker(spec=tmp_path / "spec", cases=tmp_path / "cases", change=tmp_path / "change",
                              on_start=started.append)
    assert started == [sb.name] and sb.name.startswith("airlock-check-")
    assert [e for e in fake.log if e[0] in ("create", "push", "file")] == [
        ("create", "airlock-check", "worker.yaml", [], []), ("push", "/sandbox/spec"), ("push", "/sandbox/cases"),
        ("push", "/sandbox/change")]
    ran = [text for kind, text in (e[:2] for e in fake.log if e[0] == "exec")]
    assert all("/sandbox/repo" not in text and "/sandbox/answers" not in text and "answer.schema" not in text
               for text in ran)
    sb.close()
    assert fake.alive == set()


def test_a_reviewer_s_sandbox_holds_the_repository_the_spec_and_the_ticket_and_nothing_else(fake, tmp_path):
    (tmp_path / "ticket.md").write_text("Write the thing.")
    given = {"bundle": tmp_path / "b.bundle", "branch": "airlock-review", "identity": ("A", "a@example.com"),
             "spec": tmp_path / "spec"}
    sb = session.open_reviewer(**given, ticket=tmp_path / "ticket.md")
    assert sb.name.startswith("airlock-review-")
    made = [e for e in fake.log if e[0] in ("create", "push", "file")]
    assert made[0] == ("create", "airlock-review", "worker.yaml", [], [])
    assert [e for e in made[1:] if "bundle" not in str(e)] == [("push", "/sandbox/spec"), ("file", "/sandbox/ticket.md")]
    sb.close()
    assert fake.alive == set()


def test_every_sandbox_name_airlock_makes_fits_openshells_limit():
    import re
    from pathlib import Path
    root = Path(session.__file__).parent
    prefixes = []
    for name in ("session.py", "launcher.py"):
        prefixes += re.findall(r'(?:_opened|openshell\.sandbox)\(\s*"([^"]+)"', (root / name).read_text())
    assert {"airlock-worker", "airlock-reader", "airlock-why", "airlock-check", "airlock-build", "airlock-review"} <= set(prefixes)
    for prefix in prefixes:
        assert len(f"{prefix}-abcd") <= 19, prefix


def test_a_drafter_s_sandbox_holds_the_evidence_and_no_specification_or_repository(fake, tmp_path):
    sb = session.open_drafter(evidence=tmp_path / "evidence")
    assert [e for e in fake.log if e[0] in ("create", "push", "file")] == [
        ("create", "airlock-draft", "worker.yaml", [], []), ("push", "/sandbox/evidence")]
    sb.run(["claude", "-p", "draft"])
    ran = [e[1] for e in fake.log if e[0] == "exec" and "/tmp/airlock-run.pid" in e[1] and "nohup" not in e[1]]
    assert len(ran) == 1 and "cd /sandbox &&" in ran[0] and "/sandbox/repo" not in ran[0]
    sb.close()
    assert fake.alive == set()
