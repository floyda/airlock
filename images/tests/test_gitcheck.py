import subprocess

from airlock_sandbox import gitcheck


def answer(monkeypatch, text=None, error=None):
    def run(*args, **kwargs):
        if error:
            raise error
        return subprocess.CompletedProcess(args, 0, text, "")
    monkeypatch.setattr(gitcheck.subprocess, "run", run)


def test_a_git_from_2_44_on_is_new_enough(monkeypatch):
    for text in ("git version 2.44.0\n", "git version 2.56.1\n", "git version 3.0.0\n",
                 "git version 2.50.1 (Apple Git-155)\n"):
        answer(monkeypatch, text)
        assert gitcheck.problem() is None


def test_an_older_git_is_named_with_the_version_needed_and_why(monkeypatch):
    answer(monkeypatch, "git version 2.43.0\n")
    assert gitcheck.version() == (2, 43)
    assert gitcheck.problem() == "git 2.43 is too old: airlock needs git 2.44 or newer, for --no-lazy-fetch"


def test_no_git_or_an_answer_without_a_version_is_a_problem(monkeypatch):
    answer(monkeypatch, error=FileNotFoundError("git"))
    assert "could not be asked its version" in gitcheck.problem()
    answer(monkeypatch, "wrapper 1.2\n")
    assert "could not be asked its version" in gitcheck.problem()
