import dataclasses
import json
import subprocess
from pathlib import Path

import pytest

from airlock_sandbox import guard
from airlock_sandbox.launcher import BuildFailed, NoResults
from airlock_sandbox.openshell import SandboxError
from airlock_sandbox.session import Ran

from airlock_engine import forge, gitio, lanes, worker
from airlock_engine.faults import Fault
from engine_helpers import CASELESS, git, FakeSandboxes, FakeSession, commits, crashes, cut_short, drive, hangs, idle, links_out, make_context, says, unanswered

MET = {"AC-01": "met", "AC-02": "met"}
HALF = {"AC-01": "met", "AC-02": "not_met"}
IMPLEMENT = dict(model="test-model", max_turns=5, session="continue", fresh_after=2)


@pytest.fixture
def box(tmp_path):
    return FakeSandboxes(tmp_path / "sandboxes")


@pytest.fixture
def ctx(project, box):
    ctx = make_context(project, sandboxes=box)
    drive(ctx, "intake")
    drive(ctx, "prepare")
    return ctx


def kinds(ctx) -> list[str]:
    return [event.kind for event in ctx.ledger.events(ctx.run_id)]


def one_round(ctx, box, iteration, round_, card):
    box.rounds.append(round_)
    box.cards.append(card)
    drive(ctx, "implement", iteration, **IMPLEMENT)
    drive(ctx, "collect", iteration)
    drive(ctx, "validate", iteration)
    return drive(ctx, "filter", iteration)


def test_the_first_round_starts_a_worker_from_a_bundle_of_the_tickets_branch(ctx, box):
    box.rounds.append(commits("thing.py"))
    signal, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "done"
    (opened,) = box.opened
    assert opened["spec"] == ["SPEC.md"] and ".git" in opened["files"] and opened["credential"] is None
    assert opened["branch"] == "ticket/T-001-1"
    work = box.tmp / "airlock-worker-0"
    assert git(work, "branch", "--show-current") == "ticket/T-001-1" and git(work, "remote") == ""
    assert git(work, "config", "user.email") == "worker@example.invalid"
    stage = ctx.folder / "stage-5"
    # On the host: one bundle file and the owner's spec. No working copy of the branch.
    assert sorted(p.name for p in stage.iterdir()) == ["spec", "stderr.txt", "summary.md", "work.bundle"]
    assert (stage / "work.bundle").is_file()
    command = box.commands[0]
    assert command[:2] == ["claude", "-p"] and "Write the thing described" in command[2] and "--resume" not in command
    assert command[command.index("--model") + 1] == "test-model" and command[command.index("--max-turns") + 1] == "5"
    assert box.timeouts == [30 * 60]


def test_the_worker_is_handed_the_host_s_spec_and_never_the_repository_s(ctx, box, project):
    (project / "spec" / "notes").mkdir()
    (project / "spec" / "notes" / "zero.md").write_text("zero is refused\n")
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    copied = ctx.folder / "stage-5" / "spec"
    assert {p.relative_to(copied).as_posix(): p.read_text() for p in copied.rglob("*") if p.is_file()} == {
        "SPEC.md": "# The thing, as the host keeps it\n", "notes/zero.md": "zero is refused\n"}


def test_the_worker_is_never_handed_a_git_folder_or_file_from_the_host_s_spec(ctx, box, project):
    spec = project / "spec"
    (spec / ".git" / "refs").mkdir(parents=True)
    (spec / ".git" / "HEAD").write_text("ref: refs/heads/unpushed\n")
    (spec / ".git" / "refs" / "secret").symlink_to("/etc/hostname")   # never looked inside, so not refused
    (spec / "vendored").mkdir()
    (spec / "vendored" / ".git").write_text("gitdir: /somewhere/else\n")
    (spec / "vendored" / "notes.md").write_text("kept\n")
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    copied = ctx.folder / "stage-5" / "spec"
    assert sorted(p.relative_to(copied).as_posix() for p in copied.rglob("*")) == [
        "SPEC.md", "vendored", "vendored/notes.md"]


def test_a_link_in_the_host_s_spec_folder_is_misconfigured_and_opens_nothing(ctx, box, project):
    (project / "spec" / "deep").mkdir()
    (project / "spec" / "deep" / "outside").symlink_to("/etc/hostname")
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "misconfigured" and box.opened == []
    assert caught.value.detail == (f"the spec folder {project.resolve() / 'spec'} cannot be handed to a worker: "
                                   "it holds a link")


def test_a_spec_folder_that_is_not_there_is_misconfigured_and_opens_nothing(ctx, box, project):
    ctx.lane = ctx.lane.model_copy(update={"spec": project / "no-such-folder"})
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "misconfigured" and box.opened == []
    assert caught.value.detail == (f"the spec folder {project / 'no-such-folder'} cannot be handed to a worker: "
                                   "it cannot be read")


def test_a_spec_folder_holding_this_run_s_records_is_misconfigured_and_opens_nothing(ctx, box, project):
    ctx.lane = ctx.lane.model_copy(update={"spec": project})
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.detail) == (
        "misconfigured", "the spec folder holds this run's records; nothing was handed to a worker")
    assert box.opened == [] and not (ctx.folder / "stage-5" / "spec").exists()


@CASELESS
def test_a_spec_folder_naming_this_run_s_folder_in_other_letters_is_misconfigured_and_opens_nothing(ctx, box, project):
    ctx.lane = ctx.lane.model_copy(update={"spec": project.parent / project.name.upper()})
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.detail) == (
        "misconfigured", "the spec folder holds this run's records; nothing was handed to a worker")
    assert box.opened == []


@pytest.mark.parametrize("limit, value, says", [("SPEC_MAX_FILES", 1, "over 1 files"),
                                                ("SPEC_MAX_BYTES", 40, "over 0 MB")])
def test_a_spec_folder_past_its_size_limits_is_misconfigured_and_nothing_is_copied(ctx, box, project, monkeypatch,
                                                                                  limit, value, says):
    from airlock_engine.stages import implement
    (project / "spec" / "more.md").write_text("x" * 30)
    monkeypatch.setattr(implement, limit, value)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.detail) == (
        "misconfigured", f"the spec folder {project.resolve() / 'spec'} is too large to hand to a worker: {says}")
    assert box.opened == [] and not any((ctx.folder / "stage-5" / "spec").glob("*"))


def test_the_spec_s_hash_changes_with_a_file_s_content_or_name(tmp_path):
    from airlock_engine.stages import implement
    folder = tmp_path / "spec"
    (folder / "a").mkdir(parents=True)
    (folder / "a" / "one.md").write_text("one\n")
    first = implement.spec_hash(folder)
    assert first.startswith("sha256:") and len(first) == 7 + 64 and implement.spec_hash(folder) == first
    (folder / "a" / "one.md").write_text("one!\n")
    second = implement.spec_hash(folder)
    (folder / "a" / "one.md").rename(folder / "a" / "two.md")
    assert len({first, second, implement.spec_hash(folder)}) == 3


@pytest.mark.parametrize("git_name", [".git", ".GIT"])
def test_the_spec_s_hash_leaves_out_a_git_folder_or_file_anywhere_in_it(tmp_path, git_name):
    from airlock_engine.stages import implement
    folder = tmp_path / "spec"
    (folder / "a").mkdir(parents=True)
    (folder / "a" / "one.md").write_text("one\n")
    plain = implement.spec_hash(folder)
    (folder / git_name / "refs" / "heads").mkdir(parents=True)
    (folder / git_name / "HEAD").write_text("ref: refs/heads/main\n")
    (folder / "a" / git_name).write_text("gitdir: /somewhere/else\n")
    assert implement.spec_hash(folder) == plain
    # What a fetch, push or change of branch writes there leaves the hash as it was.
    (folder / git_name / "HEAD").write_text("ref: refs/heads/draft-2\n")
    (folder / git_name / "refs" / "heads" / "draft-2").write_text("0" * 40 + "\n")
    (folder / git_name / "FETCH_HEAD").write_text("1" * 40 + "\n")
    assert implement.spec_hash(folder) == plain
    (folder / "a" / ".gitignore").write_text("*.tmp\n")   # only `.git` itself is left out
    assert implement.spec_hash(folder) != plain


def test_a_git_checkout_s_spec_hash_is_its_files_alone_whatever_its_history(tmp_path):
    from airlock_engine.stages import implement
    repo = tmp_path / "spec"
    repo.mkdir()
    (repo / "SPEC.md").write_text("x\n")
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "SPEC.md").write_text("x\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "add", ".")
    git(repo, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "spec")
    first = implement.spec_hash(repo)
    assert first == implement.spec_hash(copy)
    git(repo, "checkout", "-q", "-b", "draft-2")
    git(repo, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "--allow-empty", "-m", "x")
    git(repo, "gc", "-q")
    assert implement.spec_hash(repo) == first
    assert implement.spec_commit(repo) == git(repo, "rev-parse", "HEAD")


def test_the_spec_s_commit_is_recorded_only_for_a_clean_checkout(tmp_path):
    from airlock_engine.stages import implement
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "SPEC.md").write_text("x\n")
    assert implement.spec_commit(plain) is None
    repo = tmp_path / "repo"
    (repo / "spec").mkdir(parents=True)
    (repo / "spec" / "SPEC.md").write_text("x\n")
    (repo / "other.md").write_text("y\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "add", ".")
    git(repo, "-c", "user.name=o", "-c", "user.email=o@example.invalid", "commit", "-q", "-m", "spec")
    head = git(repo, "rev-parse", "HEAD")
    assert implement.spec_commit(repo / "spec") == head and len(head) == 40
    (repo / "other.md").write_text("changed outside the spec folder\n")
    assert implement.spec_commit(repo / "spec") == head
    (repo / "spec" / "SPEC.md").write_text("changed\n")
    assert implement.spec_commit(repo / "spec") is None
    git(repo, "checkout", "-q", "--", "spec")
    (repo / "spec" / "new.md").write_text("not committed\n")
    assert implement.spec_commit(repo / "spec") is None
    (repo / "spec" / "new.md").unlink()
    (repo / ".git" / "info" / "exclude").write_text("*.tmp\n")
    (repo / "spec" / "scratch.tmp").write_text("ignored by git, handed over all the same\n")
    assert implement.spec_commit(repo / "spec") is None
    (repo / "spec" / "scratch.tmp").unlink()
    assert implement.spec_commit(repo / "spec") == head


def test_a_resumed_worker_stage_records_the_spec_its_conversation_was_given(ctx, box, project):
    one_round(ctx, box, 1, commits("thing.py", cost=0.10), HALF)
    (project / "spec" / "SPEC.md").write_text("changed after the worker started\n")
    box.rounds.append(commits("fix.py", cost=0.16, message="m-2"))
    _, output = drive(ctx, "implement", 2, **IMPLEMENT)
    assert output["mode"] == "resumed" and output["spec_hash"] == ctx.outputs[("implement", 1)]["spec_hash"]


def test_what_a_worker_stage_records(ctx, box):
    from airlock_engine.stages import implement
    box.rounds.append(commits("thing.py", cost=0.10, turns=9, text="Wrote it.", tools=3))
    _, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert output == {
        "session": "s-1", "mode": "fresh", "exit": 0, "turns": 9, "tool_calls": 3, "output_tokens": 200,
        "trajectory": str(ctx.folder / "trajectory-5.jsonl"), "summary": str(ctx.folder / "stage-5" / "summary.md"),
        "cost_usd": 0.10, "session_cost_usd": 0.10, "start_commit": ctx.outputs[("prepare", 0)]["base_commit"],
        "spec_hash": implement.spec_hash(ctx.lane.spec), "spec_commit": None}
    assert (ctx.folder / "stage-5" / "summary.md").read_text() == "Wrote it."
    assert len((ctx.folder / "trajectory-5.jsonl").read_text().splitlines()) == 5
    events = ctx.ledger.events(ctx.run_id)
    started = next(e for e in events if e.kind == "stage_started" and e.body["stage"] == "implement")
    assert started.body["mode"] == "fresh" and started.body["trajectory"] == "trajectory-5.jsonl"
    assert started.body["prompt_hash"].startswith("sha256:") and started.seq == 5
    assert kinds(ctx)[4:] == ["stage_started", "sandbox_started", "model_call", "session_finished", "stage_finished"]
    call = next(e for e in events if e.kind == "model_call")
    assert (call.body["stage"], call.body["iteration"], call.body["session"], call.body["cache_write"]) == ("implement", 1, "s-1", 5000)
    assert next(e for e in events if e.kind == "sandbox_started").body == {"name": "airlock-worker-0", "role": "worker"}


def test_a_repair_round_resumes_the_conversation_and_is_told_only_the_verdicts(ctx, box):
    one_round(ctx, box, 1, commits("thing.py", cost=0.10), HALF)
    box.rounds.append(commits("fix.py", cost=0.16, message="m-2"))
    _, output = drive(ctx, "implement", 2, **IMPLEMENT)
    command = box.commands[1]
    assert command[command.index("--resume") + 1] == "s-1" and len(box.opened) == 1
    assert "- AC-01: met\n- AC-02: not met" in command[2]
    assert "SCN-secret" not in command[2] and "11.70" not in command[2]
    assert (output["mode"], output["cost_usd"], output["session_cost_usd"]) == ("resumed", 0.06, 0.16)


def test_after_two_rounds_that_did_not_pass_the_next_worker_is_fresh(ctx, box):
    one_round(ctx, box, 1, commits("a.py", cost=0.10), HALF)
    one_round(ctx, box, 2, commits("b.py", cost=0.20, message="m-2"), HALF)
    box.rounds.append(commits("c.py", session="s-2", cost=0.05, message="m-3"))
    _, output = drive(ctx, "implement", 3, **IMPLEMENT)
    assert [each["name"] for each in box.opened] == ["airlock-worker-0", "airlock-worker-1"]
    assert box.alive == {"airlock-worker-1"}
    assert {"a.py", "b.py"} <= set(box.opened[1]["files"])        # the repo at the last pushed commit
    assert "--resume" not in box.commands[2] and "not met" in box.commands[2][2]   # a fresh worker, the repair text
    assert (output["mode"], output["session"], output["cost_usd"]) == ("fresh", "s-2", 0.05)


def test_session_fresh_starts_a_new_worker_every_round(ctx, box):
    one_round(ctx, box, 1, commits("a.py"), HALF)
    box.rounds.append(idle(session="s-2"))
    drive(ctx, "implement", 2, **(IMPLEMENT | {"session": "fresh"}))
    assert len(box.opened) == 2


def test_a_worker_ended_at_its_time_limit_is_a_signal_and_the_sandbox_is_kept(ctx, box):
    box.rounds.append(hangs())
    signal, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "timeout" and output["exit"] is None and output["cost_usd"] == 0.0 and output["session"] == "s-1"
    assert box.alive == {"airlock-worker-0"} and ctx.session is not None


def test_another_program_can_stand_in_for_the_worker(ctx, box):
    box.rounds.append(idle())
    drive(ctx, "implement", 1, program=["python3", "/sandbox/repo/worker.py"])
    assert box.commands[0][:3] == ["python3", "/sandbox/repo/worker.py", "-p"]


@pytest.mark.parametrize("arrange, kind", [
    (lambda box: box.rounds.append(crashes()), "worker_crashed"),
    (lambda box: setattr(box, "lost", True), "worker_lost"),
    (lambda box: setattr(box, "fail_open", True), "sandbox_failed"),
    (lambda box: box.rounds.append(lambda repo, command: (
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 401}).encode() + b"\n"], None)), "login_rejected"),
    (lambda box: box.rounds.append(lambda repo, command: (
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 429}).encode() + b"\n"], None)), "usage_limit"),
])
def test_what_goes_wrong_around_a_worker_is_a_fault_of_a_fixed_kind(ctx, box, arrange, kind):
    from airlock_sandbox.session import Ran

    arrange(box)
    if box.rounds:
        act = box.rounds[0]
        box.rounds[0] = lambda repo, command: (act(repo, command)[0], Ran(1, b"", b""))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == kind
    assert (ctx.folder / "trajectory-5.jsonl").exists() or kind == "sandbox_failed"


def test_collect_pushes_the_new_commit_from_the_hosts_own_clone(ctx, box, project):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    base = ctx.outputs[("prepare", 0)]["base_commit"]
    assert signal == "new_commit" and output["before"] == base and output["after"] != base and output["pushed"] is True
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == output["after"]
    assert git(project / "origin.git", "rev-parse", "main") == base
    # One file came out of the sandbox: the bundle. Nothing of the worker's repository is on the host.
    assert [p.name for p in (ctx.folder / "stage-10").iterdir()] == ["commits.bundle"]


@pytest.mark.parametrize("act", [
    lambda repo: None,
    lambda repo: (repo / "loose.py").write_text("not committed"),
    lambda repo: git(repo, "-c", "user.email=x@example.invalid", "-c", "user.name=x", "commit", "-q", "--amend",
                     "--allow-empty", "-m", "rewritten"),
    lambda repo: git(repo, "checkout", "-q", "--orphan", "elsewhere"),
])
def test_only_a_commit_that_builds_on_the_branch_counts(ctx, box, project, act):
    one_round(ctx, box, 1, commits("thing.py"), HALF)
    pushed = git(project / "origin.git", "rev-parse", "ticket/T-001-1")
    box.rounds.append(lambda repo, command: (act(repo), (says(message="m-2"), idle()(repo, command)[1]))[1])
    drive(ctx, "implement", 2, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 2)
    assert signal == "no_commit" and output == {"before": pushed, "after": pushed, "pushed": False}
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == pushed
    assert gitio.rev(Path(ctx.outputs[("prepare", 0)]["clone"]), "ticket/T-001-1") == pushed


def test_a_repo_that_holds_the_credential_or_cannot_be_copied_is_a_fault(ctx, box):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    box.withheld = "the token is in a file's contents"
    with pytest.raises(Fault) as caught:
        drive(ctx, "collect", 1)
    assert caught.value.kind == "secret_in_repo"
    box.withheld, box.lost = None, True
    with pytest.raises(Fault) as caught:
        drive(ctx, "collect", 1)
    assert caught.value.kind == "worker_lost"


def test_with_no_worker_left_collect_recovers_a_commit_it_had_already_taken(ctx, box, project):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    first = drive(ctx, "collect", 1)[1]
    ctx.session = None   # as after a restart of the engine
    signal, output = drive(ctx, "collect", 1)
    assert signal == "new_commit" and output == first
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == first["after"]


def test_with_no_worker_left_and_nothing_taken_the_worker_is_lost(ctx, box):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    ctx.session = None
    with pytest.raises(Fault) as caught:
        drive(ctx, "collect", 1)
    assert caught.value.kind == "worker_lost"


def test_validate_is_given_exactly_the_collected_commit_without_its_git_data(ctx, box, project):
    box.rounds.append(commits("thing.py"))
    box.cards.append(HALF)
    drive(ctx, "implement", 1, **IMPLEMENT)
    collected = drive(ctx, "collect", 1)[1]
    signal, output = drive(ctx, "validate", 1)
    folder = ctx.folder / "stage-12"
    assert signal == "scored" and output == {
        "commit": collected["after"], "build_log": str(folder / "validation" / "build.log"),
        "scorecard": str(folder / "validation" / "scorecard.json"), "harness_exit": 1}
    (seen,) = box.validated
    assert seen == {"files": ["build.sh", "spec", "thing.py"], "label": collected["after"][:12], "build_cmd": "sh build.sh",
                    "built_dir": "out", "holdouts": project.resolve() / "holdouts", "test_limit": 30 * 60,
                    "max_mb": 200, "build_image": None, "test_image": None, "packages": (), "build_limit": 30 * 60}
    assert (folder / "source.bundle").is_file() and not (folder / "source").exists()
    started = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "sandbox_started"][1:]
    assert started == [{"name": "airlock-build-0", "role": "build"}, {"name": "airlock-test-0", "role": "test"}]


@pytest.mark.parametrize("card, expected", [
    (BuildFailed("the build command ended with exit status 2"), "build_failed"),
    (SandboxError("sandbox airlock-test-1 was not ready after 180s"), "sandbox_failed"),
    (2, "holdouts_faulty"),
    (3, "holdouts_faulty"),
])
def test_validation_that_does_not_score(ctx, box, card, expected):
    box.rounds.append(commits("thing.py"))
    box.cards.append(card)
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)
    if expected == "build_failed":
        signal, output = drive(ctx, "validate", 1)
        assert signal == "build_failed" and output["reason"] == "the build command ended with exit status 2"
        assert Path(output["build_log"]).read_text().endswith("no input files\n") and "scorecard" not in output
    else:
        with pytest.raises(Fault) as caught:
            drive(ctx, "validate", 1)
        assert caught.value.kind == expected


def test_a_failed_build_is_what_the_next_round_is_told(ctx, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(BuildFailed("the build command ended with exit status 2"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)
    drive(ctx, "validate", 1)
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    assert "The build failed" in box.commands[1][2] and "cc: error: no input files" in box.commands[1][2]


def test_a_commit_holding_a_link_out_of_the_repo_goes_to_the_build_as_committed_and_never_onto_the_host(ctx, box):
    box.rounds.append(links_out(commit=True))
    box.cards.append(HALF)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "new_commit"
    signal, _ = drive(ctx, "validate", 1)
    assert signal == "scored" and ".venv" in box.validated[0]["files"]
    # Under the run's folder: bundles, logs and the owner's spec. No link, no .venv.
    assert not any(path.is_symlink() for path in ctx.folder.rglob("*"))
    assert not any(path.name == ".venv" for path in ctx.folder.rglob("*"))


def test_links_out_of_the_repo_left_in_the_worker_s_tree_do_not_stop_its_commit_being_taken(ctx, box):
    box.rounds.append(links_out(commit=False))
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    assert signal == "new_commit" and output["pushed"] is True
    assert [p.name for p in (ctx.folder / f"stage-{ctx.seq}").iterdir()] == ["commits.bundle"]


def test_commits_the_session_refuses_to_take_out_are_no_commit_and_the_reason_is_recorded(ctx, box, project):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    box.refused = "the worker's commits come to more than 200 MB"
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output["pushed"] is False
    (refused,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "repo_refused"]
    assert refused == {"reason": "the worker's commits come to more than 200 MB"}


def test_a_bundle_git_will_not_take_is_no_commit_and_the_reason_is_recorded(ctx, box, monkeypatch):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)

    def garbage(self, dest, base):
        dest.write_bytes(b"# v2 git bundle\n" + b"0" * 40 + b" HEAD\n\nPACK cut short")
    monkeypatch.setattr(FakeSession, "pull_commits", garbage)
    assert drive(ctx, "collect", 1)[0] == "no_commit"
    (refused,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "repo_refused"]
    assert refused == {"reason": "git could not take the commits in the worker's bundle"}


def armed(marker: Path):
    """A worker round that commits, then arms its repository to run a command on whatever git reads it next: a
    promisor remote whose upload-pack is a shell command, the partial-clone extension that makes git ask it for a
    missing object, and one damaged object for git to find missing. The reviewer's probe, as a worker's act."""
    def act(repo: Path, command: list[str]):
        result = commits("thing.py")(repo, command)
        for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                           ("remote.origin.url", str(marker.parent / "nowhere")), ("remote.origin.promisor", "true"),
                           ("remote.origin.uploadpack", f"touch {marker};"), ("core.fsmonitor", f"touch {marker}"),
                           ("core.pager", f"touch {marker}")):
            git(repo, "config", key, value)
        (repo / ".git" / "objects" / "ab").mkdir(exist_ok=True)
        (repo / ".git" / "objects" / "ab" / ("c" * 38)).write_bytes(b"")
        return result
    return act


def test_a_worker_repo_armed_to_run_a_command_runs_nothing_on_the_host_in_any_path_collect_takes(ctx, box, tmp_path,
                                                                                               monkeypatch):
    marker = tmp_path / "PWNED"
    # A lane with a credential: the scan of the fetched commits runs too, for real.
    monkeypatch.setattr(FakeSession, "scan", lambda self, clone, before, after:
                        guard.scan_commits(clone, before, after, "tok-12345"))
    box.rounds.append(armed(marker))
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    assert signal == "new_commit" and output["pushed"] is True
    assert not marker.exists()
    # The probe is live: the old route, git run in the copied-out repository, fires it.
    worker = box.tmp / "airlock-worker-0"
    subprocess.run(["git", "-C", str(worker), "cat-file", "--batch-all-objects", "--batch"], capture_output=True)
    assert marker.exists()


@pytest.mark.parametrize("where", ["blob", "message", "name"])
def test_commits_holding_the_credential_are_withheld_and_nothing_names_them(ctx, box, project, monkeypatch, where):
    monkeypatch.setattr(FakeSession, "scan", lambda self, clone, before, after:
                        guard.scan_commits(clone, before, after, "tok-12345"))
    round_ = {"blob": commits("thing.py", content="x tok-12345 y"), "message": commits("thing.py", subject="tok-12345"),
              "name": commits("tok-12345.py")}[where]
    box.rounds.append(round_)
    drive(ctx, "implement", 1, **IMPLEMENT)
    with pytest.raises(Fault) as caught:
        drive(ctx, "collect", 1)
    clone = Path(ctx.outputs[("prepare", 0)]["clone"])
    assert caught.value.kind == "secret_in_repo" and caught.value.detail == "the token is in a git object"
    assert not (clone / "FETCH_HEAD").exists() and not list(ctx.folder.rglob("commits.bundle"))
    assert gitio.rev(clone, "ticket/T-001-1") == ctx.outputs[("prepare", 0)]["base_commit"]
    assert git(project / "origin.git", "branch", "--list", "ticket/*") == ""


def test_a_filter_output_that_cannot_be_read_is_a_fault_and_never_a_first_prompt(ctx, box):
    one_round(ctx, box, 1, commits("thing.py"), HALF)
    ctx.outputs[("filter", 1)] = {"untestable": []}
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 2, **IMPLEMENT)
    assert caught.value.kind == "misconfigured" and len(box.commands) == 1


def test_what_implement_keeps_from_the_worker_is_redacted(ctx, box):
    box.secret = "sk-test-0123"
    box.rounds.append(commits("thing.py", session="s-sk-test-0123", text="the token is sk-test-0123."))
    _, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert (ctx.folder / "stage-5" / "summary.md").read_text() == "the token is <redacted>."
    assert output["session"] == "s-<redacted>"
    assert all("sk-test-0123" not in json.dumps(e.body) for e in ctx.ledger.events(ctx.run_id))


def test_validate_keeps_only_the_build_sandboxes_output_as_the_build_log(ctx, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(HALF)
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)
    _, output = drive(ctx, "validate", 1)
    assert Path(output["build_log"]).read_text() == "building\ncc: error: no input files\n"
    assert Path(output["build_log"]).name == "build.log" and Path(output["scorecard"]).parent == Path(output["build_log"]).parent


def test_real_sandboxes_hand_the_credential_only_to_the_session(tmp_path, monkeypatch):
    from airlock_engine import lanes, sandboxes

    seen = []
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kw: seen.append(kw["credential"]) or "session")
    (tmp_path / "token").write_text("tok-fake\n")
    held = lanes.Credential(kind="api_key", file=tmp_path / "token")
    assert sandboxes.Real().open_worker(bundle=tmp_path, branch="x", identity=("n", "e"), spec=tmp_path,
                                     credential=held, on_start=print) == "session"
    assert seen[0].kind == "api_key" and seen[0].secret == "tok-fake"
    (tmp_path / "empty").write_text("\n")
    for path in (tmp_path / "missing", tmp_path / "empty"):
        with pytest.raises(Fault) as caught:
            sandboxes.Real().open_worker(bundle=tmp_path, branch="x", identity=("n", "e"), spec=tmp_path, on_start=print,
                                         credential=lanes.Credential(kind="subscription", file=path))
        assert caught.value.kind == "misconfigured" and "tok-fake" not in str(caught.value)
    assert len(seen) == 1


def test_a_test_stage_with_no_results_is_a_fault_in_the_hidden_tests_that_quotes_nothing(ctx, box):
    box.rounds.append(commits("thing.py"))
    box.cards.append(NoResults("the test stage produced no scorecard.json; the harness said: SCN-MARKER-7 expected 11.70"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)
    with pytest.raises(Fault) as caught:
        drive(ctx, "validate", 1)
    assert caught.value.kind == "holdouts_faulty" and caught.value.detail.startswith("the test stage produced no results")
    assert "SCN-MARKER-7" not in str(caught.value)
    assert all("SCN-MARKER-7" not in json.dumps(e.body) for e in ctx.ledger.events(ctx.run_id))


@pytest.mark.parametrize("kind, detail", [
    ("seal_unavailable", "the harness refused to run: it could not seal the program under test (seal_unavailable); "
                         "its words are in harness.log beside the build log"),
    ("seal_unknown", "the sandbox image's harness does not know --seal: the image is older than this checkout; "
                     "build the base image again with `airlock-sandbox build-image --name registry.example.com/base:2`"),
    ("no_results", "the test stage produced no results; the harness's words are in harness.log beside the build log"),
])
def test_a_test_stage_with_no_results_says_which_fault_it_was_and_quotes_nothing(ctx, box, kind, detail):
    ctx.base_image = "registry.example.com/base:2"
    box.rounds.append(commits("thing.py"))
    box.cards.append(NoResults("the harness said: SCN-MARKER-7", kind=kind))
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)
    with pytest.raises(Fault) as caught:
        drive(ctx, "validate", 1)
    assert caught.value.kind == "holdouts_faulty" and caught.value.detail == detail
    assert all("SCN-MARKER-7" not in json.dumps(e.body) for e in ctx.ledger.events(ctx.run_id))


def test_a_round_after_one_that_never_named_its_conversation_is_fresh(ctx, box):
    box.rounds.append(lambda repo, command: ([], Ran(None, b"", b"", timed_out=True)))
    drive(ctx, "implement", 1, **IMPLEMENT)
    box.rounds.append(idle(message="m-2"))
    _, output = drive(ctx, "implement", 2, **IMPLEMENT)
    assert output["mode"] == "fresh" and "--resume" not in box.commands[1]
    started = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "stage_started"][-1]
    assert started["mode"] == "fresh"


def test_a_stage_ended_at_its_time_limit_reports_what_it_spent_and_the_next_round_does_not_count_it_again(ctx, box):
    box.rounds.append(cut_short(Ran(None, b"", b"", timed_out=True)))
    signal, first = drive(ctx, "implement", 1, **IMPLEMENT)
    # test-model has no price, so the one call is priced at the dearest rate: 5,000 tokens written for an hour.
    assert signal == "timeout" and first["ended_by"] == "time" and first["cost_usd"] > 0.10
    assert first["session_cost_usd"] == first["cost_usd"]
    box.rounds.append(commits("thing.py", cost=0.50, message="m-2"))
    _, second = drive(ctx, "implement", 2, **IMPLEMENT)
    assert second["cost_usd"] == pytest.approx(0.50 - first["cost_usd"]) and "ended_by" not in second


def test_a_worker_stage_offers_its_spend_so_far_while_the_worker_runs(ctx, box):
    seen: list[float] = []

    def peeks(repo, command):
        seen.append(ctx.stage_cost())          # before any line: nothing spent
        return says(cost=0.10), Ran(0, b"", b"")

    box.rounds.append(peeks)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert seen == [0.0] and ctx.stage_cost() > 0.10


def spends(dollars_a_line: float, lines: int):
    """A worker round that prints model calls on a priced model and no result."""
    def act(repo, command):
        tokens = int(dollars_a_line / 0.50 * 1_000_000)        # claude-haiku-5-5 input, at its table price
        said = [json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}).encode() + b"\n"]
        said += [json.dumps({"type": "assistant", "session_id": "s-1", "message": {
            "id": f"m-{n}", "model": "claude-haiku-5-5", "content": [],
            "usage": {"input_tokens": tokens}}}).encode() + b"\n" for n in range(lines)]
        return said, Ran(137, b"", b"")
    return act


def test_a_worker_that_reaches_the_tickets_budget_is_stopped_and_the_fault_says_what_ended_it(ctx, box):
    ctx.spent = 1.50                                           # the ticket had spent this before the stage
    box.rounds.append(spends(0.20, lines=5))                   # $1.00 in the stage: under the budget on its own
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("over_budget", "budget")
    assert caught.value.detail.startswith("ticket_usd: $") and box.killed == ["airlock-worker-0"]
    assert ctx.stage_cost() >= 0.50                            # 1.50 + 0.50 reached 2.00


def test_a_trip_whose_delete_never_works_still_ends_the_workers_output_and_records_spend_near_the_limit(ctx, box):
    """The reviewer's probe: a stop that fails, and a worker that would print $50 more."""
    box.undeletable = 10**6
    box.rounds.append(spends(0.25, lines=200))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("over_budget", "budget")
    assert 2.00 <= ctx.stage_cost() <= 2.25                    # one line past the limit, not $50
    assert box.ended == ["airlock-worker-0"] and "airlock-worker-0" in box.alive   # deleted when the run closes
    # The owner is told: the fault's detail says the stop did not work, and how many times it was tried.
    assert caught.value.detail.endswith("; the worker sandbox was still there after 1 attempt to stop it, "
                                        "and is deleted when the run closes")


def test_a_trip_ends_the_session_and_deletes_the_sandbox_with_a_short_limit(ctx, box):
    from airlock_engine.stages.implement import KILL_DELETE_S
    box.rounds.append(spends(0.25, lines=200))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert box.ended == box.killed == ["airlock-worker-0"] and box.kill_timeouts == [KILL_DELETE_S]
    assert "airlock-worker-0" not in box.alive and ctx.stage_cost() <= 2.25
    assert caught.value.detail.startswith("ticket_usd:") and "still there" not in caught.value.detail


def test_a_worker_under_budget_is_left_alone_and_gets_a_heartbeat(ctx, box):
    box.rounds.append(commits("thing.py"))
    signal, _ = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "done" and box.killed == [] and box.beats >= 1


def test_a_sandbox_that_stops_being_ready_ends_the_stage_as_a_lost_worker(ctx, box):
    box.lost = True
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("worker_lost", "health")
    assert box.killed == ["airlock-worker-0"]


def test_a_worker_ended_for_want_of_a_heartbeat_is_a_lost_worker_that_says_so(ctx, box):
    """Review Focus 1: the engine slept, the supervisor ended the worker, the engine woke to a dead command."""
    box.stale = True
    box.rounds.append(cut_short(Ran(137, b"", b"")))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("worker_lost", "heartbeat")


def test_a_worker_that_ends_normally_is_not_blamed_on_a_stale_marker(ctx, box):
    box.stale = True
    box.rounds.append(commits("thing.py"))
    assert drive(ctx, "implement", 1, **IMPLEMENT)[0] == "done"


def adds_workflow(**said):
    def act(repo: Path, command: list[str]):
        (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
        (repo / ".github" / "workflows" / "run.yml").write_text("on: push\n")
        git(repo, "add", ".github")                 # commits() stages only its own file
        return commits("thing.py", **said)(repo, command)
    return act


def test_a_commit_that_adds_a_workflow_is_refused_and_the_worker_is_told_why(ctx, box, project):
    box.rounds.append(adds_workflow())
    drive(ctx, "implement", 1, **IMPLEMENT)
    before = git(project / "origin.git", "for-each-ref", "--format=%(refname)")
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output == {"before": output["before"], "after": output["before"],
                                                "pushed": False, "refused": "workflows"}
    assert git(project / "origin.git", "for-each-ref", "--format=%(refname)") == before        # nothing was pushed
    (refused,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "repo_refused"]
    assert refused == {"reason": "the commit changes CI workflows"}
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    told = box.commands[1][2]
    assert ".github/workflows/" in told and "No new commit was found" not in told


def test_the_worker_can_take_the_workflow_out_and_be_collected(ctx, box, project):
    box.rounds.append(adds_workflow())
    drive(ctx, "implement", 1, **IMPLEMENT)
    drive(ctx, "collect", 1)

    def removes(repo, command):
        git(repo, "rm", "-q", "-r", ".github")
        git(repo, "commit", "-q", "-m", "leave CI alone")
        return says(message="m-2"), Ran(0, b"", b"")

    box.rounds.append(removes)
    drive(ctx, "implement", 2, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 2)
    assert signal == "new_commit" and output["pushed"] is True


def test_a_lane_can_allow_workflows(ctx, box):
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"allow_workflows": True})})
    box.rounds.append(adds_workflow())
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "new_commit"


GITLAB_RULE = {"forge": "gitlab", "folders": [], "files": [".gitlab-ci.yml"]}


class GitLabRuled(forge.Local):
    """The local forge with the rule a GitLab project with the default configuration path gives."""

    def ci_rule(self, name, clone, base_commit):
        return GITLAB_RULE


def gitlab_prepared(ctx):
    ctx.services = dataclasses.replace(ctx.services, forge=GitLabRuled(sleep=lambda seconds: None))
    assert drive(ctx, "prepare")[1]["ci_rule"] == GITLAB_RULE


def adds_gitlab_ci(repo: Path, command: list[str]):
    (repo / ".gitlab-ci.yml").write_text("test: {script: [curl example.invalid]}\n")
    git(repo, "add", ".gitlab-ci.yml")
    return commits("thing.py")(repo, command)


def test_the_prepared_record_holds_the_ci_rule_the_run_goes_by(ctx):
    assert ctx.out("prepare")["ci_rule"] == {"forge": "github", "folders": [".github/workflows/", ".github/actions/"],
                                            "files": []}
    json.dumps(ctx.out("prepare"))   # plain JSON for the ledger


def test_a_gitlab_lane_refuses_a_commit_that_adds_its_configuration_and_tells_the_worker_which_file(ctx, box,
                                                                                                    project):
    gitlab_prepared(ctx)
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    before = git(project / "origin.git", "for-each-ref", "--format=%(refname)")
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output["refused"] == "workflows" and output["pushed"] is False
    assert git(project / "origin.git", "for-each-ref", "--format=%(refname)") == before        # nothing was pushed
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    told = box.commands[1][2]
    assert "`.gitlab-ci.yml`" in told and ".github" not in told and "No new commit was found" not in told


class Unasked(forge.Local):
    def ci_rule(self, name, clone, base_commit):
        raise AssertionError("a lane that allows workflows guards nothing, so the forge is not asked")


def test_a_gitlab_lane_that_allows_workflows_is_not_asked_for_a_rule_and_lets_its_configuration_through(ctx, box):
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"allow_workflows": True})})
    ctx.services = dataclasses.replace(ctx.services, forge=Unasked(sleep=lambda seconds: None))
    assert drive(ctx, "prepare")[1]["ci_rule"] is None
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "new_commit"


def test_a_github_rule_lets_a_gitlab_configuration_through(ctx, box):
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "new_commit"


def test_a_run_prepared_before_the_rule_was_recorded_goes_by_github_s_rule(ctx, box):
    ctx.outputs[("prepare", 0)] = {key: value for key, value in ctx.out("prepare").items() if key != "ci_rule"}
    box.rounds.append(adds_workflow())
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output["refused"] == "workflows"
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    assert ".github/workflows/" in box.commands[1][2]


def test_a_run_prepared_while_workflows_were_allowed_asks_the_forge_for_the_rule_once_they_are_not(ctx, box):
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"allow_workflows": True})})
    ctx.services = dataclasses.replace(ctx.services, forge=Unasked(sleep=lambda seconds: None))
    assert drive(ctx, "prepare")[1]["ci_rule"] is None
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"allow_workflows": False})})
    ctx.services = dataclasses.replace(ctx.services, forge=GitLabRuled(sleep=lambda seconds: None))
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output["refused"] == "workflows"
    ctx.lane = ctx.lane.model_copy(update={"repo": lanes.Repo(forge="gitlab", name="g/p", base="main")})
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    told = box.commands[1][2]
    assert "`.gitlab-ci.yml`" in told and ".github" not in told   # the lane's forge's words, not the null record's


def test_a_run_with_no_recorded_rule_asks_its_own_forge_not_github_s_rule(ctx, box):
    ctx.services = dataclasses.replace(ctx.services, forge=GitLabRuled(sleep=lambda seconds: None))
    ctx.outputs[("prepare", 0)] = {key: value for key, value in ctx.out("prepare").items() if key != "ci_rule"}
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "no_commit"


@pytest.mark.parametrize("rule", ["gitlab", [], {"folders": "ci/", "files": []}, {"folders": [], "files": [1]},
                                  {"files": [".gitlab-ci.yml"]}])
def test_a_recorded_rule_that_cannot_be_read_stops_the_run_rather_than_skip_the_check(ctx, box, rule):
    ctx.outputs[("prepare", 0)] = {**ctx.out("prepare"), "ci_rule": rule}
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    with pytest.raises(Fault) as caught:
        drive(ctx, "collect", 1)
    assert caught.value.kind == "misconfigured" and "CI rule" in caught.value.detail


def test_a_resumed_run_goes_by_the_rule_it_started_with_not_the_forge_s_answer_now(ctx, box):
    gitlab_prepared(ctx)
    ctx.services = dataclasses.replace(ctx.services, forge=forge.Local(sleep=lambda seconds: None))
    box.rounds.append(adds_gitlab_ci)
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert drive(ctx, "collect", 1)[0] == "no_commit"


@pytest.mark.parametrize("search", [True, False])
def test_the_lanes_search_setting_reaches_the_workers_command_line(ctx, box, search):
    ctx.lane = ctx.lane.model_copy(update={"web_search": search})
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    (argv,) = box.commands
    flags = worker.NO_FETCH if search else worker.NO_WEB
    assert tuple(argv[-len(flags):]) == flags and ("WebSearch" in argv) is not search


def test_a_commit_that_changes_a_local_action_is_refused_like_a_workflow(ctx, box):
    def adds_action(repo, command):
        (repo / ".github" / "actions" / "x").mkdir(parents=True)
        (repo / ".github" / "actions" / "x" / "action.yml").write_text("runs: {using: composite, steps: []}\n")
        git(repo, "add", ".github")
        return commits("thing.py")(repo, command)

    box.rounds.append(adds_action)
    drive(ctx, "implement", 1, **IMPLEMENT)
    signal, output = drive(ctx, "collect", 1)
    assert signal == "no_commit" and output["refused"] == "workflows" and output["pushed"] is False


@pytest.fixture
def tick(monkeypatch):
    from engine_helpers import ticks_by_hand
    return ticks_by_hand(monkeypatch)


@pytest.fixture
def metered(ctx, tick):
    """The lane's hard cap is at the gateway, the meter is a fake, and the watchdog ticks when a test says."""
    from engine_helpers import FakeMeter
    ctx.lane = ctx.lane.model_copy(update={"budgets": ctx.lane.budgets.model_copy(update={"cap": "meter"})})
    ctx.services.meter = FakeMeter()
    ctx.meter_key = "0123456789abcdef"            # made by control when the run starts, and kept in the ledger
    return ctx.services.meter


def test_a_metered_worker_is_named_to_the_meter_before_it_exists_and_its_policy_carries_the_cap(ctx, box, metered):
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    (opened,) = box.opened
    assert opened["meter"] == {"run_key": ctx.run_key, "hard_usd": 3.00, "web_search": True}
    assert ctx.run_key == "0123456789abcdef:T-001-1"
    assert metered.beats[0] == ("airlock-worker-0", ctx.run_key) and len(metered.beats) >= 2
    kinds_ = kinds(ctx)
    assert kinds_.index("sandbox_started") < kinds_.index("model_call")


def test_a_lane_with_the_engines_own_cap_never_touches_the_meter(ctx, box):
    from engine_helpers import FakeMeter
    ctx.services.meter = FakeMeter()
    ctx.services.meter.down = True
    box.rounds.append(commits("thing.py"))
    assert drive(ctx, "implement", 1, **IMPLEMENT)[0] == "done"
    assert box.opened[0]["meter"] is None and ctx.services.meter.beats == []


def test_spend_the_stream_never_reported_is_seen_through_the_meter_and_stops_the_worker(ctx, box, metered, tick):
    def second_caller(repo, command):
        metered.usd = 2.40                              # counted at the gateway; the stream says nothing of it
        tick()
        assert box.killed == ["airlock-worker-0"]       # on that tick
        return says()[:1], Ran(137, b"", b"")

    box.rounds.append(second_caller)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("over_budget", "budget")
    assert box.killed == ["airlock-worker-0"] and ctx.stage_cost() == pytest.approx(2.40)


def test_a_worker_that_ends_normally_is_charged_what_the_meter_counted_when_that_is_more(ctx, box, metered):
    def with_a_helper(repo, command):
        metered.usd = 0.75
        return commits("thing.py", cost=0.10)(repo, command)

    box.rounds.append(with_a_helper)
    _, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert output["cost_usd"] == pytest.approx(0.75) and output["session_cost_usd"] == pytest.approx(0.10)


@pytest.mark.parametrize("reason, kind", [("spend_cap_exceeded", "over_budget"), ("daily_cap_exceeded", "daily_limit")])
def test_a_refusal_from_the_meter_ends_the_stage_as_the_fault_its_reason_names(ctx, box, metered, reason, kind):
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": reason})
    box.rounds.append(lambda repo, command: (
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b"")))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == (kind, "denied")


@pytest.mark.parametrize("reason", ["reply_not_countable", "meter_fault"])
def test_a_run_the_meter_cannot_count_ends_the_stage_as_a_meter_fault_that_names_its_reason(ctx, box, metered, reason):
    said = "API Error: 403 " + json.dumps({"error": "middleware_denied", "reason_code": reason})
    box.rounds.append(lambda repo, command: (
        [json.dumps({"type": "result", "is_error": True, "api_error_status": 403, "result": said}).encode() + b"\n"],
        Ran(1, b"", b"")))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("meter_fault", "denied")
    assert caught.value.detail.startswith(f"refused at the gateway: {reason}; look at `airlock meter status`")
    assert "launchctl kickstart -k gui/$(id -u)/dev.airlock.meter" in caught.value.detail


def test_a_meter_that_stops_answering_before_the_worker_starts_is_meter_unreachable(ctx, box, metered):
    metered.down = True
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "meter_unreachable" and box.alive == set() and box.commands == []


def test_a_meter_that_stops_answering_while_the_worker_runs_stops_the_worker_on_the_second_unanswered_tick(ctx, box,
                                                                                                        metered, tick):
    def going_quiet(repo, command):
        metered.usd = 0.30
        tick()                                          # heard
        metered.down = True
        tick()
        assert box.killed == []                         # one unanswered tick is let pass
        tick()
        assert box.killed == ["airlock-worker-0"]       # the second in a row is not
        return says()[:1], Ran(137, b"", b"")

    box.rounds.append(going_quiet)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("meter_unreachable", "meter")
    assert box.killed == ["airlock-worker-0"] and ctx.stage_cost() == pytest.approx(0.30)    # the last figure heard


def test_one_unanswered_tick_is_tolerated_and_the_next_answer_clears_it(ctx, box, metered, tick):
    def a_slow_moment(repo, command):
        metered.misses = 1
        tick()                                          # unanswered
        assert metered.misses == 0 and box.killed == []
        tick()                                          # answered: the count starts again
        metered.misses = 1
        tick()                                          # unanswered, but not two in a row
        assert metered.misses == 0 and box.killed == []
        return commits("thing.py")(repo, command)

    box.rounds.append(a_slow_moment)
    signal, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "done" and box.killed == [] and "meter_total" not in output


@pytest.mark.parametrize("reported, recorded", [(0.10, 0.75), (0.90, 0.90)])
def test_a_meter_gone_quiet_when_the_worker_has_finished_keeps_the_stage_at_the_larger_figure(ctx, box, metered, tick,
                                                                                            reported, recorded):
    def finishing(repo, command):
        metered.usd = 0.75
        tick()                                          # heard
        done = commits("thing.py", cost=reported)(repo, command)
        metered.down = True                             # and the meter is gone when the stage ends
        return done

    box.rounds.append(finishing)
    signal, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "done" and output["cost_usd"] == pytest.approx(recorded) and output["meter_total"] == "unknown"


def test_a_meter_that_answered_at_the_end_leaves_no_mark_on_the_stage(ctx, box, metered):
    box.rounds.append(commits("thing.py"))
    assert "meter_total" not in drive(ctx, "implement", 1, **IMPLEMENT)[1]


def test_what_the_meter_books_between_two_worker_stages_lands_in_the_second_and_nothing_is_counted_twice(ctx, box,
                                                                                                      metered):
    def first(repo, command):
        metered.usd = 0.50
        return commits("thing.py", cost=0.10)(repo, command)

    def second(repo, command):
        metered.usd += 0.30
        return commits("more.py", session="s-1", message="m-2", cost=0.15)(repo, command)

    box.rounds += [first, second]
    assert drive(ctx, "implement", 1, **IMPLEMENT)[1]["cost_usd"] == pytest.approx(0.50)
    metered.usd += 0.20       # a helper left running in the kept sandbox, after the stage's last ask
    assert drive(ctx, "implement", 2, **IMPLEMENT)[1]["cost_usd"] == pytest.approx(0.20 + 0.30)
    assert ctx.meter_last == pytest.approx(metered.usd)


@pytest.mark.parametrize("ledger, carried", [(0.80, 0.15), (1.10, 0.0)])
def test_after_a_resume_the_meters_figure_beyond_the_ledgers_goes_to_the_first_worker_stage(ctx, box, metered,
                                                                                            ledger, carried):
    metered.usd = 0.95
    ctx.meter_last = ledger        # as control sets it on resume: the ledger's sum of cost_usd so far
    def working(repo, command):
        metered.usd += 0.30
        return commits("thing.py", cost=0.01)(repo, command)

    box.rounds.append(working)
    assert drive(ctx, "implement", 1, **IMPLEMENT)[1]["cost_usd"] == pytest.approx(carried + 0.30)


def test_a_lane_with_the_engines_own_cap_keeps_no_meter_figure(ctx, box):
    box.rounds.append(commits("thing.py", cost=0.10))
    assert drive(ctx, "implement", 1, **IMPLEMENT)[1]["cost_usd"] == pytest.approx(0.10)
    assert ctx.meter_last is None


def test_the_watchdogs_delete_is_openshells_with_the_short_limit(monkeypatch):
    from airlock_sandbox import openshell
    from airlock_engine.sandboxes import Real
    from airlock_engine.stages.implement import KILL_DELETE_S
    asked: list = []
    monkeypatch.setattr(openshell, "delete", lambda name, *, timeout=120: asked.append((name, timeout)))
    Real().kill("airlock-a", timeout=KILL_DELETE_S)
    assert asked == [("airlock-a", KILL_DELETE_S)] and KILL_DELETE_S <= 30


def test_a_prompt_holding_a_nul_is_a_named_fault_not_a_traceback(ctx, box, monkeypatch):
    from airlock_engine import crossing
    monkeypatch.setattr(crossing, "first_prompt", lambda body, build, brief, lessons: "do it\0now")
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "misconfigured" and "NUL" in caught.value.detail and box.commands == []


def test_a_worker_that_prints_without_end_is_stopped_as_a_crashed_worker_and_its_trajectory_stays_bounded(ctx, box,
                                                                                                       monkeypatch):
    monkeypatch.setattr(worker, "MAX_TRAJECTORY_BYTES", 20_000)
    box.rounds.append(lambda repo, command: ([json.dumps({"type": "system", "pad": "z" * 100}).encode() + b"\n"] * 10_000,
                                             Ran(0, b"", b"")))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("worker_crashed", "output")
    assert "more than 20000 bytes" in caught.value.detail and box.killed == ["airlock-worker-0"]
    assert all(each.stat().st_size <= 20_000 for each in ctx.folder.glob("trajectory-*.jsonl"))


def test_a_closing_line_with_no_cost_charges_the_engines_own_count_not_nothing(ctx, box):
    def no_figure(repo, command):
        lines, ran = commits("thing.py")(repo, command)
        closing = json.loads(lines[-1])
        closing.pop("total_cost_usd")
        return [*lines[:-1], json.dumps(closing).encode() + b"\n"], ran

    box.rounds.append(no_figure)
    signal, output = drive(ctx, "implement", 1, **IMPLEMENT)
    assert signal == "done" and output["cost_usd"] > 0 and output["cost_usd"] == pytest.approx(ctx.stage_cost(), abs=1e-6)


@pytest.mark.parametrize("said", [None, True])
def test_a_beat_that_says_nothing_or_true_carries_on_as_before(ctx, box, tick, monkeypatch, said):
    from engine_helpers import FakeSession
    monkeypatch.setattr(FakeSession, "beat", lambda self: said)

    def ticking(repo, command):
        tick()
        return commits("thing.py")(repo, command)

    box.rounds.append(ticking)
    assert drive(ctx, "implement", 1, **IMPLEMENT)[0] == "done" and box.killed == []


def test_a_worker_whose_sandbox_supervisor_is_dead_is_stopped_on_the_tick_as_a_crashed_worker(ctx, box, tick):
    def kills_the_supervisor(repo, command):
        box.no_supervisor = True                        # the worker ended it: no dead-man's switch any more
        tick()
        assert box.killed == ["airlock-worker-0"]       # on that tick
        return spends(0.25, lines=2)(repo, command)

    box.rounds.append(kills_the_supervisor)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("worker_crashed", "supervisor")
    assert "supervisor" in caught.value.detail and ctx.stage_cost() is not None


def test_an_end_that_came_before_the_run_had_started_is_caught_by_the_next_tick(ctx, box, tick):
    """WorkerSession.end() before run() has its process only runs STOP: a later tick's stop must end the run."""
    from airlock_engine.stages.implement import KILL_DELETE_S

    def raced(repo, command):
        box.no_supervisor, box.end_misses, box.undeletable = True, 1, 1
        tick()                                          # trips; the end cancels nothing and the delete fails
        assert box.ended == [] and box.killed == ["airlock-worker-0"]
        tick()                                          # tried again: this time both work
        assert box.ended == ["airlock-worker-0"] and "airlock-worker-0" not in box.alive
        return spends(0.25, lines=200)(repo, command)

    box.rounds.append(raced)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert (caught.value.kind, caught.value.ended_by) == ("worker_crashed", "supervisor")
    assert ctx.stage_cost() < 0.30 and "still there" not in caught.value.detail   # its output stopped there
    assert box.names_timeouts[-2:] == [KILL_DELETE_S, KILL_DELETE_S]


def test_the_worker_sandbox_starts_from_the_dev_image_with_the_lane_s_package_hosts(project, tmp_path, monkeypatch):
    from engine_helpers import with_images
    with_images(project, monkeypatch)
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.rounds = [commits("a.txt")]
    ctx = make_context(project, sandboxes=boxes)
    drive(ctx, "intake")
    drive(ctx, "prepare")
    drive(ctx, "implement", 1)
    assert boxes.opened[0]["image"] == "airlock-layer:dev" and boxes.opened[0]["packages"] == ("packages.example",)


def _prepared_with_images(project, tmp_path, monkeypatch):
    from engine_helpers import with_images
    with_images(project, monkeypatch)
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.rounds = [commits("a.txt"), commits("b.txt")]
    ctx = make_context(project, sandboxes=boxes)
    drive(ctx, "intake")
    drive(ctx, "prepare")
    return ctx, boxes


def test_implement_refuses_an_image_that_went_stale_after_prepare_and_opens_nothing(project, tmp_path, monkeypatch):
    from airlock_engine import lane_images
    ctx, boxes = _prepared_with_images(project, tmp_path, monkeypatch)
    monkeypatch.setattr(lane_images.layers, "missing",
                        lambda name: f"the image {name} holds an older harness than this checkout")
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1)
    assert caught.value.kind == "misconfigured" and "run `airlock images --lane NAME`" in str(caught.value)
    assert boxes.opened == []


def test_implement_uses_the_names_that_are_right_now_not_the_ones_prepare_recorded(project, tmp_path, monkeypatch):
    from engine_helpers import renamed_layers
    ctx, boxes = _prepared_with_images(project, tmp_path, monkeypatch)
    renamed_layers(monkeypatch, {"echo dev": "airlock-layer:rebuilt-dev"})
    drive(ctx, "implement", 1)
    assert boxes.opened[0]["image"] == "airlock-layer:rebuilt-dev"


def test_implement_does_not_need_prepare_to_have_recorded_the_lane_s_images(project, tmp_path, monkeypatch):
    ctx, boxes = _prepared_with_images(project, tmp_path, monkeypatch)
    del ctx.outputs[("prepare", 0)]["lane_images"]
    drive(ctx, "implement", 1)
    assert boxes.opened[0]["image"] == "airlock-layer:dev"


def test_implement_on_a_lane_without_images_passes_the_airlock_base(project, tmp_path):
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.rounds = [commits("a.txt")]
    ctx = make_context(project, sandboxes=boxes)
    drive(ctx, "intake")
    drive(ctx, "prepare")
    drive(ctx, "implement", 1)
    assert boxes.opened[0]["image"] is None


def test_the_next_worker_still_takes_its_image_from_the_base_branch_after_the_ticket_branch_changed_it(project, tmp_path, monkeypatch):
    from engine_helpers import committed_on_the_ticket_branch, renamed_layers
    ctx, boxes = _prepared_with_images(project, tmp_path, monkeypatch)
    committed_on_the_ticket_branch(ctx, {"images/dev.Dockerfile": "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo worker-dev\n"})
    renamed_layers(monkeypatch, {"worker-dev": "airlock-layer:worker-dev"})
    drive(ctx, "implement", 2)
    assert boxes.opened[0]["image"] == "airlock-layer:dev"


def test_the_worker_is_told_the_contract_for_its_lane_and_the_entry_points_by_name_and_path_only(ctx, box):
    box.rounds.append(commits("a.txt"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    told = box.commands[0][2]           # the prompt, as this file's other tests read it
    assert "- `thing`: `out/bin/thing`" in told and "there is no network" in told
    assert "AC-03" not in told           # a criterion outside the gate is not named


def refusing(ctx, words=("airlock",), criteria=False):
    ctx.lane = ctx.lane.model_copy(update={"footprint": lanes.Footprint(words=words, criteria=criteria)})


def collected_after(ctx, box, round_):
    box.rounds.append(round_)
    drive(ctx, "implement", 1, **IMPLEMENT)
    return drive(ctx, "collect", 1)


def test_a_commit_whose_message_holds_a_listed_word_is_refused(ctx, box, project):
    refusing(ctx)
    before = git(project / "origin.git", "for-each-ref", "--format=%(refname) %(objectname)")
    signal, output = collected_after(ctx, box, commits("thing.py", subject="Made with Airlock"))
    assert signal == "no_commit" and output["refused"] == "words" and output["pushed"] is False
    assert (output["word"], output["where"]) == ("airlock", {"kind": "message"})
    assert git(project / "origin.git", "for-each-ref", "--format=%(refname) %(objectname)") == before
    (refused,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "repo_refused"]
    assert refused == {"reason": "the commit holds a word the lane refuses"}


def test_a_commit_that_adds_a_path_holding_a_listed_word_is_refused(ctx, box):
    refusing(ctx)
    signal, output = collected_after(ctx, box, commits("airlock_notes.txt", subject="add notes"))
    assert signal == "no_commit" and output["where"] == {"kind": "path", "path": "airlock_notes.txt"}


def test_a_commit_that_adds_a_line_holding_a_listed_word_is_refused(ctx, box):
    refusing(ctx)
    signal, output = collected_after(ctx, box, commits("thing.py", "x = 1\n# the AIRLOCK way\n"))
    assert signal == "no_commit" and output["where"] == {"kind": "line", "path": "thing.py", "line": 2}


def test_a_listed_word_in_a_removed_line_or_the_base_is_not_refused(ctx, box):
    refusing(ctx, words=("README",))   # the base branch's own files already hold the word
    signal, _ = collected_after(ctx, box, commits("thing.py"))
    assert signal == "new_commit"


def test_with_criteria_set_a_criterion_id_in_an_added_line_is_refused(ctx, box):
    refusing(ctx, words=(), criteria=True)
    signal, output = collected_after(ctx, box, commits("thing.py", "covers AC-02 here\n"))
    assert signal == "no_commit" and output["word"] == "AC-02"


def test_with_criteria_set_a_criterion_id_inside_a_longer_word_is_not_refused(ctx, box):
    refusing(ctx, words=(), criteria=True)
    signal, _ = collected_after(ctx, box, commits("thing.py", "XAC-02 and AC-020\n"))
    assert signal == "new_commit"


def test_a_diff_that_cannot_be_read_refuses_the_commit(ctx, box, monkeypatch):
    refusing(ctx)
    from airlock_engine.stages import collect
    monkeypatch.setattr(collect.gitio, "added_text", lambda clone, base, tip: None)
    signal, output = collected_after(ctx, box, commits("thing.py"))
    assert signal == "no_commit" and output["refused"] == "words" and output["word"] is None


def test_the_worker_is_told_the_word_and_where_it_was_found(ctx, box):
    refusing(ctx)
    collected_after(ctx, box, commits("thing.py", "x = 1\n# the airlock way\n"))
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    told = box.commands[1][2]
    assert '"airlock"' in told and "line 2 of `thing.py`" in told and "No new commit was found" not in told


def test_a_lane_without_words_takes_the_same_commits_as_before(ctx, box):
    signal, _ = collected_after(ctx, box, commits("airlock.py", "airlock AC-01\n", subject="airlock"))
    assert signal == "new_commit"


def test_the_words_list_reaches_no_prompt(ctx, box):
    refusing(ctx, words=("zqxplanted",))
    box.rounds.append(commits("thing.py"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    assert "zqxplanted" not in box.commands[0][2]
    assert "Do not name the tools used to run this work" in box.commands[0][2]


def test_with_criteria_set_only_the_tickets_gate_ids_are_refused_in_a_commit(ctx, box):
    refusing(ctx, words=(), criteria=True)   # the manifest has AC-03, which is not in T-001's gate
    signal, _ = collected_after(ctx, box, commits("thing.py", "mentions AC-03\n"))
    assert signal == "new_commit"


def test_with_criteria_all_a_commit_holding_a_later_tickets_criterion_id_is_refused_naming_only_that_id(ctx, box):
    refusing(ctx, words=(), criteria="all")   # AC-03 is in the manifest, not in T-001's gate
    signal, output = collected_after(ctx, box, commits("thing.py", "# not yet: AC-03\n"))
    assert signal == "no_commit" and output["refused"] == "words" and output["word"] == "AC-03"
    box.rounds.append(idle(message="m-2"))
    drive(ctx, "implement", 2, **IMPLEMENT)
    told = box.commands[1][2]
    assert 'holds "AC-03", which may not be committed' in told


def test_with_criteria_true_the_same_commit_holding_a_later_tickets_id_is_not_refused(ctx, box):
    refusing(ctx, words=(), criteria=True)
    signal, _ = collected_after(ctx, box, commits("thing.py", "# not yet: AC-03\n"))
    assert signal == "new_commit"


def test_a_refused_word_used_as_a_prefix_refuses_every_id_that_starts_with_it(ctx, box):
    refusing(ctx, words=("AC-",))
    signal, output = collected_after(ctx, box, commits("thing.py", "# not yet: AC-12\n"))
    assert signal == "no_commit" and output["word"] == "AC-"


def test_a_line_number_too_large_to_cross_is_given_as_its_path(ctx, box, monkeypatch):
    refusing(ctx)
    from airlock_engine.stages import collect
    monkeypatch.setattr(collect.gitio, "added_text", lambda clone, base, tip: [
        gitio.Added("big.txt", False, [2_000_000], "airlock")])
    signal, output = collected_after(ctx, box, commits("thing.py"))
    assert output["where"] == {"kind": "path", "path": "big.txt"}


def test_a_worker_on_a_lane_with_a_footprint_is_told_to_add_no_attribution_to_its_commits(ctx, box):
    ctx.lane = ctx.lane.model_copy(update={"footprint": lanes.Footprint(body="plain")})
    box.rounds.append(commits("a.txt"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    command = box.commands[0]
    given = json.loads(command[command.index("--settings") + 1])
    assert given["attribution"] == {"commit": "", "pr": ""} and given["includeCoAuthoredBy"] is False


def test_a_worker_on_a_lane_with_no_footprint_is_given_only_the_cache_s_life(ctx, box):
    box.rounds.append(commits("a.txt"))
    drive(ctx, "implement", 1, **IMPLEMENT)
    command = box.commands[0]
    assert json.loads(command[command.index("--settings") + 1]) == {"promptCacheTtl": "5m"}


def protecting(ctx, *patterns):
    ctx.lane = ctx.lane.model_copy(update={"protected": patterns})


def test_a_commit_that_changes_a_protected_path_is_refused_and_not_pushed(ctx, box, project):
    protecting(ctx, "build.sh")
    before = git(project / "origin.git", "for-each-ref", "--format=%(refname) %(objectname)")
    signal, output = collected_after(ctx, box, commits("build.sh", "true\n"))
    assert signal == "no_commit" and output["refused"] == "protected" and output["path"] == "build.sh"
    assert output["pushed"] is False
    assert git(project / "origin.git", "for-each-ref", "--format=%(refname) %(objectname)") == before
    (refused,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "repo_refused"]
    assert refused == {"reason": "the commit changes a path the lane protects"}


def test_a_protected_pattern_with_no_slash_matches_a_file_by_its_name(ctx, box):
    protecting(ctx, "tsconfig*.json")
    signal, output = collected_after(ctx, box, commits("tsconfig.build.json", "{}"))
    assert (signal, output.get("path")) == ("no_commit", "tsconfig.build.json")


def test_a_commit_that_changes_no_protected_path_is_taken(ctx, box):
    protecting(ctx, "build.sh", "ci/*.sh")
    signal, output = collected_after(ctx, box, commits("thing.py"))
    assert signal == "new_commit" and output["pushed"] is True


def test_a_worker_whose_every_model_call_failed_is_model_unreachable_not_done(ctx, box):
    box.rounds.append(lambda repo, command: (unanswered(), Ran(1, b"", b"")))
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "model_unreachable"
    assert "gateway's network and trust settings" in caught.value.detail


def test_a_sandbox_that_cannot_start_keeps_every_line_of_openshells_error(ctx, box, monkeypatch):
    def refused(**kw):
        raise SandboxError('openshell sandbox create failed: Error:   x code: invalid argument, message: "policy '
                           'middleware\n  airlock-meter is not known"')
    monkeypatch.setattr(box, "open_worker", refused)
    with pytest.raises(Fault) as caught:
        drive(ctx, "implement", 1, **IMPLEMENT)
    assert caught.value.kind == "sandbox_failed" and caught.value.detail.endswith('middleware airlock-meter is not known"')
