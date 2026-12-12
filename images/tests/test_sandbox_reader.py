"""A reader's sandbox, for real: what it holds, where its commands run, and how one answer comes out."""
import pytest

from airlock_sandbox import openshell, session
from airlock_sandbox.openshell import SandboxError

pytestmark = pytest.mark.sandbox


@pytest.fixture
def given(tmp_path):
    spec, cases = tmp_path / "spec", tmp_path / "cases"
    spec.mkdir()
    cases.mkdir()
    (spec / "SPEC.md").write_text("spec\n")
    (cases / "case-1").write_text("an input\n")
    (cases / "case-2").write_text("another\n")
    (tmp_path / "answer.schema.json").write_text('{"type": "integer"}')
    return spec, cases, tmp_path / "answer.schema.json"


def test_a_reader_s_sandbox_holds_the_spec_the_cases_and_the_format_and_no_repository(given, tmp_path):
    spec, cases, answer_format = given
    with session.open_reader(spec=spec, cases=cases, answer_format=answer_format) as sb:
        listed = sb.run(["sh", "-c", "pwd; ls /sandbox; ls /sandbox/cases; cat /sandbox/answer.schema.json; echo; "
                                     "test -e /sandbox/repo && echo REPO; ls -A /sandbox/answers | wc -l"])
        assert sb.state() == ""
        name = sb.name
    lines = listed.stdout.decode().splitlines()
    assert listed.exit_code == 0 and lines[0] == "/sandbox"
    assert "REPO" not in lines and {"spec", "cases", "answers", "answer.schema.json"} <= set(lines)
    assert "case-1" in lines and "case-2" in lines and '{"type": "integer"}' in lines and lines[-1].strip() == "0"
    assert name not in openshell.names()


def test_an_answer_comes_out_through_the_limit_and_a_link_or_a_pipe_does_not(given, tmp_path):
    spec, cases, answer_format = given
    with session.open_reader(spec=spec, cases=cases, answer_format=answer_format) as sb:
        wrote = sb.run(["sh", "-c", "cd /sandbox/answers && echo 1 > case-1.json && ln -s /sandbox/spec/SPEC.md "
                                    "case-2.json && mkfifo case-3.json && yes | head -c 70000 > big.json"])
        assert wrote.exit_code == 0
        sb.pull_capped("/sandbox/answers/case-1.json", tmp_path / "out" / "case-1.json", limit=65536)
        for refused in ("case-2.json", "case-3.json", "none.json"):
            with pytest.raises(SandboxError):
                sb.pull_capped(f"/sandbox/answers/{refused}", tmp_path / "out" / refused, limit=65536)
        with pytest.raises(openshell.OverLimit):
            sb.pull_capped("/sandbox/answers/big.json", tmp_path / "out" / "big.json", limit=65536)
    assert (tmp_path / "out" / "case-1.json").read_bytes() == b"1\n"
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["case-1.json"]
