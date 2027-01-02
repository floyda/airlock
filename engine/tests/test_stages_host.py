import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from airlock_engine import crossing, forge, gitio, lanes
from airlock_engine.faults import Fault
from airlock_engine.graph import StageNode
from airlock_engine.stages import STAGES, deliver
from engine_helpers import (TICKET, FakeSandboxes, committed_on_the_ticket_branch, git, make_context,
                            with_images)


def run(ctx, stage, iteration=0):
    ctx.iteration = iteration
    ctx.seq = ctx.ledger.next_seq(ctx.run_id)
    signal, output = STAGES[stage].run(ctx, StageNode(stage))
    ctx.signals[(stage, iteration)], ctx.outputs[(stage, iteration)] = signal, output
    return signal, output


def scored(ctx, tmp_path, criteria, iteration=1):
    card = tmp_path / f"scorecard-{iteration}.json"
    card.write_text(json.dumps({"criteria": criteria, "holdouts_hash": "sha256:abc", "scenarios": [
        {"id": "SCN-secret", "criteria": ["AC-01"], "result": "fail", "step": 2, "reason": "expected 11.70"}]}))
    ctx.outputs[("validate", iteration)] = {"scorecard": str(card)}


def test_intake_accepts_a_ticket_whose_gate_has_hidden_tests(project):
    signal, output = run(make_context(project), "intake")
    assert signal == "accepted"
    assert (output["id"], output["title"], output["gate"]) == ("T-001", "Write the thing", ["AC-01", "AC-02"])
    assert output["body_hash"].startswith("sha256:")


def test_intake_refuses_a_gate_with_no_hidden_tests_and_a_ticket_it_cannot_read(project):
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("AC-02", "AC-09"))
    assert run(make_context(project), "intake") == ("refused", {"reason": "no hidden tests for AC-09"})
    (project / "tickets" / "T-001.md").write_text("no header\n")
    signal, output = run(make_context(project), "intake")
    assert signal == "refused" and "header" in output["reason"]


def with_footprint(project, footprint: str) -> None:
    from engine_helpers import LANES
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f"    footprint:  {footprint}\n    budgets:"))


def test_intake_refuses_a_ticket_whose_body_holds_a_criterion_id_on_a_plain_body_lane(project):
    with_footprint(project, "{body: plain, criteria: true}")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Leave AC-03 for later. Write the thing described"))
    signal, output = run(make_context(project), "intake")
    assert signal == "refused" and output == {"reason": "the ticket's title or body holds \"AC-03\", which this "
                                              "lane's plain pull request body may not; reword the ticket, for "
                                              "example by naming what to build rather than the criteria"}


def test_intake_refuses_a_ticket_whose_title_holds_a_refused_word_on_a_plain_body_lane(project):
    with_footprint(project, "{body: plain, words: [airlock]}")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("title: Write the thing", "title: Write the thing for Airlock"))
    assert run(make_context(project), "intake")[0] == "refused"


def test_intake_accepts_a_ticket_holding_a_criterion_id_on_a_lane_without_a_plain_body(project):
    with_footprint(project, "{criteria: true}")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Leave AC-03 for later. Write the thing described"))
    assert run(make_context(project), "intake")[0] == "accepted"


def test_a_run_whose_spec_no_longer_names_every_id_stops_as_misconfigured_in_words_that_name_no_id(project, tmp_path):
    with_footprint(project, "{criteria: all}")
    (project / "spec" / "SPEC.md").write_text("AC-01 and AC-02 only.\n")
    sandboxes = FakeSandboxes(tmp_path / "sandboxes")
    ctx = make_context(project, sandboxes=sandboxes)
    with pytest.raises(Fault) as caught:
        run(ctx, "prepare")
    assert caught.value.kind == "misconfigured" and "AC-" not in str(caught.value)
    assert not (ctx.folder / "clone.git").exists()
    (project / "spec" / "SPEC.md").write_text("AC-01, AC-02 and AC-03.\n")
    assert run(ctx, "prepare")[0] == "ready"


def test_prepare_makes_a_clean_clone_with_the_tickets_branch_at_the_base(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "sandboxes"))
    signal, output = run(ctx, "prepare")
    clone = Path(output["clone"])
    assert signal == "ready" and clone == ctx.folder / "clone.git" and output["branch"] == "ticket/T-001-1"
    assert output["base_commit"] == git(project / "origin.git", "rev-parse", "main")
    assert gitio.rev(clone, "ticket/T-001-1") == output["base_commit"]
    (clone / "stale").write_text("x")
    run(ctx, "prepare")
    assert not (clone / "stale").exists()


def test_prepare_pushes_nothing(project, tmp_path):
    run(make_context(project, sandboxes=FakeSandboxes(tmp_path / "sandboxes")), "prepare")
    assert git(project / "origin.git", "branch", "--format=%(refname:short)") == "main"


@pytest.mark.parametrize("criteria, signal, untestable", [
    ({"AC-01": "met", "AC-02": "met", "AC-03": "not_met"}, "passed", []),
    ({"AC-01": "met", "AC-02": "not_met"}, "not_passed", []),
    ({"AC-01": "met", "AC-02": "error"}, "untestable", ["AC-02"]),
    ({"AC-01": "not_tested", "AC-02": "met"}, "untestable", ["AC-01"]),
    ({"AC-01": "met"}, "untestable", ["AC-02"]),
])
def test_filter_reduces_a_scorecard_to_the_gate(project, tmp_path, criteria, signal, untestable):
    ctx = make_context(project)
    run(ctx, "intake")
    scored(ctx, tmp_path, criteria)
    got, output = run(ctx, "filter", iteration=1)
    assert got == signal and output["untestable"] == untestable and output["holdouts_hash"] == "sha256:abc"
    assert [each["id"] for each in output["verdicts"]] == ["AC-01", "AC-02"]
    assert set(json.dumps(output).split('"')) & {"SCN-secret", "expected 11.70", "AC-03"} == set()


def card_with(ctx, tmp_path, criteria, scenarios, iteration=1):
    card = tmp_path / f"scorecard-{iteration}.json"
    card.write_text(json.dumps({"criteria": criteria, "holdouts_hash": "sha256:abc", "scenarios": scenarios}))
    ctx.outputs[("validate", iteration)] = {"scorecard": str(card)}


def test_filter_counts_the_failing_checks_under_each_criterion_and_the_distinct_ones_in_all(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    scenarios = [{"id": "SCN-a", "criteria": ["AC-01", "AC-02"], "result": "fail"},
                 {"id": "SCN-b", "criteria": ["AC-02"], "result": "error"},
                 {"id": "SCN-c", "criteria": ["AC-02"], "result": "pass"},
                 {"id": "SCN-d", "criteria": ["AC-01"], "result": "pass"},
                 {"id": "SCN-e", "criteria": ["AC-03"], "result": "fail"}]   # not under the gate
    card_with(ctx, tmp_path, {"AC-01": "not_met", "AC-02": "not_met", "AC-03": "not_met"}, scenarios)
    signal, output = run(ctx, "filter", iteration=1)
    assert signal == "not_passed"
    assert output["verdicts"] == [{"id": "AC-01", "verdict": "not met", "failing": 1, "checks": 2, "carried": False},
                                  {"id": "AC-02", "verdict": "not met", "failing": 2, "checks": 3, "carried": False}]
    assert output["failing_all"] == 2


def test_filter_treats_scenarios_it_cannot_count_as_a_scorecard_it_cannot_read(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    for scenarios in (None, "SCN-a", [{"id": "SCN-a", "criteria": "AC-01", "result": "fail"}], ["SCN-a"]):
        card = tmp_path / "card.json"
        card.write_text(json.dumps({"criteria": {"AC-01": "met", "AC-02": "met"},
                                    **({"scenarios": scenarios} if scenarios is not None else {})}))
        ctx.outputs[("validate", 1)] = {"scorecard": str(card)}
        with pytest.raises(Fault) as caught:
            run(ctx, "filter", iteration=1)
        assert caught.value.kind == "holdouts_faulty"


def test_filter_never_reads_a_missing_or_broken_scorecard_as_a_verdict(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    for text in (None, "not json", "[1]"):
        card = tmp_path / "card.json"
        card.unlink(missing_ok=True)
        if text is not None:
            card.write_text(text)
        ctx.outputs[("validate", 1)] = {"scorecard": str(card)}
        with pytest.raises(Fault) as caught:
            run(ctx, "filter", iteration=1)
        assert caught.value.kind == "holdouts_faulty"


def deliverable(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "sandboxes"))
    run(ctx, "intake")
    run(ctx, "prepare")
    said = tmp_path / "summary.md"
    said.write_text("Wrote the thing. The spec does not say what happens at zero.\n")
    ctx.outputs[("implement", 2)] = {"summary": str(said)}
    scored(ctx, tmp_path, {"AC-01": "met", "AC-02": "met"}, iteration=2)
    run(ctx, "filter", iteration=2)
    ctx.event("stage_started", {"stage": "implement", "iteration": 2, "mode": "resumed"})
    ctx.event("stage_finished", {"stage": "implement", "iteration": 2, "signal": "done", "output": {},
                                 "duration_s": 20.0, "cost_usd": 0.16})
    return ctx


def test_deliver_opens_a_pull_request_that_says_what_was_done_and_how_it_was_judged(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    signal, output = run(ctx, "deliver")
    assert signal == "delivered" and output == {"number": 1, "url": f"{project.resolve() / 'origin.git'}#1", "opened": True,
                                               "draft": False}
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert (made["branch"], made["base"], made["title"]) == ("ticket/T-001-1", "main", "T-001: Write the thing")
    body = made["body"]
    assert "Write the thing described in `spec/SPEC.md`." in body
    assert "| AC-01 | met |" in body and "| AC-02 | met |" in body
    assert "Iterations: 2." in body and "Cost: $0.16." in body and "run T-001-1" in body
    assert "## Worker's summary (the worker's own words, not checked)\n\n> Wrote the thing. The spec does not say " \
           "what happens at zero.\n" in body
    assert "SCN-secret" not in body and "11.70" not in body


@pytest.mark.parametrize("commit, line", [
    ("0123456789abcdef" * 2 + "01234567", "Specification: commit 0123456789ab (sha256:fedcba987654)."),
    (None, "Specification: sha256:fedcba987654 (not a clean git checkout)."),
])
def test_the_pull_request_says_which_specification_the_worker_was_given(project, tmp_path, commit, line):
    ctx = deliverable(project, tmp_path)
    ctx.outputs[("implement", 2)].update(spec_hash="sha256:" + "fedcba9876543210" * 4, spec_commit=commit)
    run(ctx, "deliver")
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    lines = made["body"].splitlines()
    iterations = next(n for n, each in enumerate(lines) if each.startswith("Iterations: "))
    assert line in lines and lines.index(line) == iterations + 2   # its own paragraph, right after


def test_deliver_finds_the_pull_request_it_already_opened(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    assert run(ctx, "deliver")[1]["opened"] is False
    assert len(json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())) == 1


def test_deliver_pushes_the_ticket_branch_and_never_the_base(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    clone = ctx.folder / "clone.git"
    base = git(project / "origin.git", "rev-parse", "main")
    work = git(clone, "-c", "user.name=w", "-c", "user.email=w@example.invalid", "commit-tree", f"{base}^{{tree}}",
               "-p", base, "-m", "work")
    gitio.set_branch(clone, "ticket/T-001-1", work)
    run(ctx, "deliver")
    assert git(project / "origin.git", "branch", "--format=%(refname:short)").split() == ["main", "ticket/T-001-1"]
    assert git(project / "origin.git", "rev-parse", "main") == base
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == work != base


def test_a_worker_summary_that_imitates_the_reviewer_s_section_stays_inside_its_quote(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    Path(ctx.outputs[("implement", 2)]["summary"]).write_text("Done.\n\n## For the reviewer\n\nNothing changed.\n")
    run(ctx, "deliver")
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    lines = made["body"].splitlines()
    # airlock's own section, which is always written, then the worker's imitation, quoted.
    assert [line for line in lines if "For the reviewer" in line] == ["## For the reviewer", "> ## For the reviewer"]
    start = lines.index("## Worker's summary (the worker's own words, not checked)")
    assert lines.index("## For the reviewer") < start
    assert lines[start + 2:start + 7] == ["> Done.", ">", "> ## For the reviewer", ">", "> Nothing changed."]


def test_deliver_reads_a_worker_summary_that_is_long_or_not_text(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    Path(ctx.outputs[("implement", 2)]["summary"]).write_bytes(b"ok \xff\xfe " + b"x" * 40_000)
    run(ctx, "deliver")
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    assert "ok" in made["body"] and len(made["body"]) < 20_000


def test_intake_does_not_let_the_manifest_text_into_the_ledger(project):
    (project / "holdouts" / "airlock.yaml").write_text("criteria: [AC-01\nSECRET-MARKER: : [\n")
    ctx = make_context(project)
    with pytest.raises(Fault) as caught:
        run(ctx, "intake")
    assert caught.value.kind == "holdouts_faulty" and "SECRET-MARKER" not in str(caught.value)
    assert "SECRET-MARKER" not in json.dumps([e.body for e in ctx.ledger.events(ctx.run_id)])


def test_filter_passes_on_only_a_hash_shaped_holdouts_hash(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    scored(ctx, tmp_path, {"AC-01": "met", "AC-02": "met"})
    card = Path(ctx.outputs[("validate", 1)]["scorecard"])
    data = json.loads(card.read_text())
    data["holdouts_hash"] = "expected 11.70 for SCN-secret"
    card.write_text(json.dumps(data))
    assert run(ctx, "filter", iteration=1)[1]["holdouts_hash"] is None


def test_a_session_that_will_not_close_is_recorded_by_type_only(project):
    ctx = make_context(project)

    class Stuck:
        def close(self):
            raise RuntimeError("token sk-secret")

    ctx.session = Stuck()
    ctx.drop_session()
    assert ctx.session is None
    (event,) = [e for e in ctx.ledger.events(ctx.run_id) if e.kind == "session_close_failed"]
    assert event.body == {"error": "RuntimeError"}


def test_deliver_refuses_a_branch_that_is_the_base(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    ctx.outputs[("prepare", 0)]["branch"] = "main"
    with pytest.raises(Fault) as caught:
        run(ctx, "deliver")
    assert caught.value.kind == "misconfigured"
    assert not (project / "origin.git" / "airlock-pull-requests.json").exists()


def test_prepare_records_the_image_the_run_will_use(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "sandboxes"))
    _, output = run(ctx, "prepare")
    assert output["image"] == {"name": "airlock-base:test", "id": "sha256:feed", "harness_hash": "sha256:cafe"}


def test_prepare_names_the_lane_s_images_from_the_base_commit_in_its_own_clone(project, tmp_path, monkeypatch):
    with_images(project, monkeypatch)
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    signal, output = run(ctx, "prepare")
    assert signal == "ready" and output["lane_images"] == {"dev": "airlock-layer:dev", "run": "airlock-layer:run"}


def test_prepare_faults_when_an_image_is_not_built_for_the_base_commit(project, tmp_path, monkeypatch):
    with_images(project, monkeypatch, missing="the image airlock-layer:x is not built")
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    with pytest.raises(Fault) as caught:
        run(ctx, "prepare")
    assert caught.value.kind == "misconfigured" and "run `airlock images --lane NAME`" in str(caught.value)


def test_a_lane_without_images_prepares_as_before(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    assert run(ctx, "prepare")[1]["lane_images"] == {"dev": None, "run": None}


def test_validate_builds_on_the_dev_image_with_the_package_hosts_and_tests_on_the_run_image(project, tmp_path, monkeypatch):
    with_images(project, monkeypatch)
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.cards = [{"AC-01": "met", "AC-02": "met"}]
    ctx = make_context(project, sandboxes=boxes)
    run(ctx, "prepare")
    ctx.outputs[("collect", 1)] = {"after": ctx.out("prepare")["base_commit"]}
    run(ctx, "validate", iteration=1)
    said = boxes.validated[0]
    assert (said["build_image"], said["test_image"]) == ("airlock-layer:dev", "airlock-layer:run")
    assert said["packages"] == ("packages.example",) and said["build_limit"] == 30 * 60


def _validated(project, tmp_path, monkeypatch, **with_kwargs):
    with_images(project, monkeypatch, **with_kwargs)
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.cards = [{"AC-01": "met", "AC-02": "met"}]
    ctx = make_context(project, sandboxes=boxes)
    run(ctx, "prepare")
    ctx.outputs[("collect", 1)] = {"after": ctx.out("prepare")["base_commit"]}
    return ctx, boxes


def test_validate_refuses_an_image_that_went_stale_after_prepare_and_starts_nothing(project, tmp_path, monkeypatch):
    from airlock_engine import lane_images
    ctx, boxes = _validated(project, tmp_path, monkeypatch)
    monkeypatch.setattr(lane_images.layers, "missing",
                        lambda name: f"the image {name} holds an older harness than this checkout")
    with pytest.raises(Fault) as caught:
        run(ctx, "validate", iteration=1)
    assert caught.value.kind == "misconfigured" and "run `airlock images --lane NAME`" in str(caught.value)
    assert boxes.validated == []


def test_validate_uses_the_names_that_are_right_now_not_the_ones_prepare_recorded(project, tmp_path, monkeypatch):
    from engine_helpers import renamed_layers
    ctx, boxes = _validated(project, tmp_path, monkeypatch)
    renamed_layers(monkeypatch, {"echo dev": "airlock-layer:rebuilt-dev", "ARG": "airlock-layer:rebuilt-run"})
    run(ctx, "validate", iteration=1)
    assert (boxes.validated[0]["build_image"], boxes.validated[0]["test_image"]) == (
        "airlock-layer:rebuilt-dev", "airlock-layer:rebuilt-run")


def test_validate_does_not_need_prepare_to_have_recorded_the_lane_s_images(project, tmp_path, monkeypatch):
    ctx, boxes = _validated(project, tmp_path, monkeypatch)
    del ctx.outputs[("prepare", 0)]["lane_images"]
    run(ctx, "validate", iteration=1)
    assert (boxes.validated[0]["build_image"], boxes.validated[0]["test_image"]) == (
        "airlock-layer:dev", "airlock-layer:run")


def test_validate_on_a_lane_without_images_passes_the_airlock_base(project, tmp_path):
    boxes = FakeSandboxes(tmp_path / "boxes")
    boxes.cards = [{"AC-01": "met", "AC-02": "met"}]
    ctx = make_context(project, sandboxes=boxes)
    run(ctx, "prepare")
    ctx.outputs[("collect", 1)] = {"after": ctx.out("prepare")["base_commit"]}
    run(ctx, "validate", iteration=1)
    assert (boxes.validated[0]["build_image"], boxes.validated[0]["test_image"]) == (None, None)


def test_validate_takes_the_images_from_the_base_branch_whatever_the_ticket_branch_changed(project, tmp_path, monkeypatch):
    from engine_helpers import committed_on_the_ticket_branch, renamed_layers
    ctx, boxes = _validated(project, tmp_path, monkeypatch)
    new = committed_on_the_ticket_branch(ctx, {
        "images/dev.Dockerfile": "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo worker-dev\n",
        "images/run.Dockerfile": "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo worker-run\n"})
    ctx.outputs[("collect", 1)] = {"after": new}
    renamed_layers(monkeypatch, {"worker-dev": "airlock-layer:worker-dev", "worker-run": "airlock-layer:worker-run"})
    run(ctx, "validate", iteration=1)
    assert (boxes.validated[0]["build_image"], boxes.validated[0]["test_image"]) == (
        "airlock-layer:dev", "airlock-layer:run")


def pull_request_body(project) -> str:
    (made,) = json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())
    return made["body"]


def on_the_base_branch(project, files: dict[str, str]) -> None:
    seed = project.parent / "seed"
    for name, text in files.items():
        (seed / name).write_text(text)
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "base files")
    git(seed, "push", "-q", str(project / "origin.git"), "main")


def deleted_on_the_ticket_branch(ctx, path: str) -> None:
    prepared = ctx.out("prepare")
    work = ctx.folder / "worker-copy"
    git(ctx.folder, "clone", "-q", "-b", prepared["branch"], prepared["clone"], str(work))
    git(work, "rm", "-q", path)
    git(work, "-c", "user.name=w", "-c", "user.email=w@example.invalid", "commit", "-q", "-m", "delete")
    git(work, "push", "-q", "origin", f"HEAD:refs/heads/{prepared['branch']}")


def with_lock_file(project) -> None:
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(
        "    graph:      default\n", "    lock:       deps.lock\n    graph:      default\n", 1))


def test_the_pull_request_flags_a_changed_image_definition_and_counts_the_lock_file_s_lines(project, tmp_path, monkeypatch):
    with_images(project, monkeypatch)
    with_lock_file(project)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"deps.lock": "a 1\nb 1\n",
                                         "images/dev.Dockerfile": "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN echo more\n"})
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert "## For the reviewer" in body
    assert "**This pull request changes the dev image definition, `images/dev.Dockerfile`.**" in body
    assert "run image definition" not in body
    assert "The lock file `deps.lock` changed: 2 lines added, 0 removed." in body


def test_the_pull_request_says_when_a_lock_file_the_lane_names_did_not_change(project, tmp_path):
    with_lock_file(project)
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    assert "The lock file `deps.lock` did not change." in pull_request_body(project)


def reviewer_section(body: str) -> list[str]:
    """The paragraphs under ## For the reviewer, up to the next heading or airlock's last line."""
    after = body.split("## For the reviewer\n\n", 1)[1]
    return after.split("\n\n## ", 1)[0].split("\n\nOpened by airlock", 1)[0].split("\n\n")


def with_review_size(project, lines: int) -> None:
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(
        "    graph:      default\n", f"    review:     {{max_added_lines: {lines}}}\n    graph:      default\n", 1))


def test_the_pull_request_has_a_reviewer_section_with_only_the_size_on_a_lane_with_neither_images_nor_a_lock_file(
        project, tmp_path):
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    assert reviewer_section(pull_request_body(project)) == ["This change adds 0 lines and removes 0 lines in 0 files."]


def test_a_delivered_pull_request_states_the_lines_added_and_removed_and_the_files_changed(project, tmp_path):
    with_lock_file(project)
    on_the_base_branch(project, {"notes.txt": "one\ntwo\nthree\n"})
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"notes.txt": "one\n2\nthree\n", "deps.lock": "a 1\nb 1\n"})
    signal, _ = run(ctx, "deliver")
    assert signal == "delivered"
    assert reviewer_section(pull_request_body(project)) == [
        "This change adds 3 lines and removes 1 lines in 2 files.",
        "The lock file `deps.lock` changed: 2 lines added, 0 removed."]


def test_a_binary_file_counts_as_a_changed_file_and_the_line_says_how_many_were_binary(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"blob.bin": "\0\1\2", "a.txt": "a\n"})
    run(ctx, "deliver")
    assert reviewer_section(pull_request_body(project))[0] == \
        "This change adds 1 lines and removes 0 lines in 2 files, 1 of them binary."


def test_a_change_over_the_lane_s_review_size_gets_the_note_and_the_run_still_passes(project, tmp_path):
    with_review_size(project, 2)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n2\n3\n"})
    signal, output = run(ctx, "deliver")
    assert signal == "delivered" and output["opened"] is True
    assert reviewer_section(pull_request_body(project))[0] == (
        "This change adds 3 lines and removes 0 lines in 1 files. "
        "This is over the lane's review size of 2 added lines.")


def test_a_change_at_exactly_the_review_size_gets_no_note(project, tmp_path):
    with_review_size(project, 3)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n2\n3\n"})
    run(ctx, "deliver")
    assert reviewer_section(pull_request_body(project))[0] == "This change adds 3 lines and removes 0 lines in 1 files."


def test_a_lane_without_a_review_size_gets_the_count_and_no_note(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "\n".join(map(str, range(5000))) + "\n"})
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert reviewer_section(body)[0] == "This change adds 5000 lines and removes 0 lines in 1 files."
    assert "review size" not in body


def test_a_pull_request_rewritten_after_feedback_is_counted_against_the_run_s_base_commit(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n2\n"})
    run(ctx, "deliver")
    shutil.rmtree(ctx.folder / "worker-copy")
    committed_on_the_ticket_branch(ctx, {"b.txt": "1\n"})
    ctx.rounds, ctx.feedback = [1, 3], ((2, "Add b.\n"),)
    run(ctx, "deliver")
    assert reviewer_section(pull_request_body(project))[0] == "This change adds 3 lines and removes 0 lines in 2 files."


def test_a_count_that_fails_writes_the_fixed_sentence_and_the_run_carries_on(project, tmp_path, monkeypatch):
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n"})
    monkeypatch.setattr(gitio, "change_size", lambda *args: None)
    signal, _ = run(ctx, "deliver")
    assert signal == "delivered"
    assert reviewer_section(pull_request_body(project)) == ["The size of this change could not be counted."]


def test_a_count_that_times_out_writes_the_fixed_sentence_and_the_run_carries_on(project, tmp_path, monkeypatch):
    with_review_size(project, 1)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n2\n"})
    real = gitio.subprocess.run

    def slow(command, *args, **kwargs):
        if "--numstat" in command and "-z" in command:
            raise subprocess.TimeoutExpired(command, gitio.LIMIT)
        return real(command, *args, **kwargs)
    monkeypatch.setattr(gitio.subprocess, "run", slow)
    assert run(ctx, "deliver")[0] == "delivered"
    assert reviewer_section(pull_request_body(project)) == ["The size of this change could not be counted."]


@pytest.mark.parametrize("size, review", [
    (gitio.Size(1, 2, 3, 0), None), (gitio.Size(10, 0, 4, 2), lanes.Review(max_added_lines=5)), (None, None)])
def test_the_size_line_is_one_line_of_plain_words_with_no_markdown(size, review):
    line = deliver.size_line(size, review)
    assert "\n" not in line and not set(line) & set("*_`#[]|>")


def test_the_pull_request_flags_a_dev_image_definition_the_worker_deleted(project, tmp_path, monkeypatch):
    with_images(project, monkeypatch)
    ctx = deliverable(project, tmp_path)
    deleted_on_the_ticket_branch(ctx, "images/dev.Dockerfile")
    run(ctx, "deliver")
    assert "**This pull request changes the dev image definition, `images/dev.Dockerfile`.**" in pull_request_body(project)


def test_the_pull_request_says_the_lock_file_changed_when_the_worker_replaced_its_content(project, tmp_path):
    with_lock_file(project)
    on_the_base_branch(project, {"deps.lock": "a 1\nb 1\n"})
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"deps.lock": "a 1\nb 2\nc 1\n"})
    run(ctx, "deliver")
    assert "The lock file `deps.lock` changed: 2 lines added, 1 removed." in pull_request_body(project)


def test_the_pull_request_says_the_lock_file_was_deleted_when_the_commit_deleted_it(project, tmp_path):
    with_lock_file(project)
    on_the_base_branch(project, {"deps.lock": "a 1\n"})
    ctx = deliverable(project, tmp_path)
    deleted_on_the_ticket_branch(ctx, "deps.lock")
    run(ctx, "deliver")
    assert "The lock file `deps.lock` was deleted." in pull_request_body(project)


def test_a_git_failure_while_working_out_the_reviewer_s_note_stops_the_delivery_with_nothing_opened_or_pushed(project, tmp_path, monkeypatch):
    with_lock_file(project)
    ctx = deliverable(project, tmp_path)
    pushed = []
    monkeypatch.setattr(ctx.services.forge, "push", lambda *args: pushed.append(args))

    def boom(*args):
        raise gitio.GitError("boom")
    monkeypatch.setattr(gitio, "changed", boom)
    with pytest.raises(gitio.GitError, match="boom"):
        run(ctx, "deliver")
    assert pushed == [] and not (project / "origin.git" / "airlock-pull-requests.json").exists()


PLANTED = "PLANTED-7f3a"


def planted_card(ctx, tmp_path, iteration):
    """A scorecard with the marker in every place it has text of its own."""
    card_with(ctx, tmp_path, {"AC-01": "met", "AC-02": "not_met", f"AC-{PLANTED}": "not_met"}, [
        {"id": f"SCN-{PLANTED}", "criteria": ["AC-02", f"AC-{PLANTED}"], "result": "fail", "step": 1,
         "reason": f"expected {PLANTED}", "stdout": PLANTED},
        {"id": f"SCN-{PLANTED}-2", "criteria": ["AC-01"], "result": "pass", "step": None, "reason": None},
        {"id": f"SCN-{PLANTED}-3", "criteria": ["AC-02"], "result": f"fail {PLANTED}", "step": 2, "reason": PLANTED},
    ], iteration=iteration)
    card = Path(ctx.outputs[("validate", iteration)]["scorecard"])
    card.write_text(card.read_text()[:-1] + f', "project": "{PLANTED}", "holdouts_hash": "{PLANTED}"}}')


def test_a_marker_planted_in_a_scorecard_reaches_no_prompt_and_no_pull_request_body(project, tmp_path):
    ctx = deliverable(project, tmp_path)
    for iteration in (3, 4):
        planted_card(ctx, tmp_path, iteration)
        run(ctx, "filter", iteration=iteration)
    assert ctx.outputs[("filter", 4)]["failing_all"] == 2
    prompts = [crossing.first_prompt(TICKET, "sh build.sh"),
               crossing.repair_prompt(TICKET, "sh build.sh", crossing.from_run(ctx.signals, ctx.outputs, 3)),
               crossing.repair_prompt(TICKET, "sh build.sh", crossing.from_run(ctx.signals, ctx.outputs, 4))]
    assert "AC-02: not met (2 of 2 checks fail)" in prompts[2] and "After the attempt before this one, 2 failed." in prompts[2]
    ctx.outputs[("filter", 4)] = {**ctx.outputs[("filter", 4)], "verdicts": [
        {**each, "verdict": "met"} for each in ctx.outputs[("filter", 4)]["verdicts"]]}
    run(ctx, "deliver")
    bodies = [each["body"] for each in json.loads((project / "origin.git" / "airlock-pull-requests.json").read_text())]
    for text in (*prompts, *bodies):
        assert PLANTED not in text and "SCN" not in text and "scenario" not in text.lower()
    assert len(bodies) == 1


def test_a_marker_a_checker_prints_reaches_no_prompt(project, tmp_path):
    """A real harness run, with a hidden checker that prints the marker on both streams and says no: its scorecard
    is fed to filter, and neither prompt nor the filter's output holds the marker."""
    from airlock_harness import loader, scorecard
    hidden, build = tmp_path / "hidden", tmp_path / "build"
    for path, text in ((build / "bin" / "say", "#!/bin/sh\necho hello\n"),
                       (hidden / "checkers" / "loud", f"#!/bin/sh\necho {PLANTED}\necho {PLANTED} >&2\nexit 1\n")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    (hidden / "airlock.yaml").write_text("project: tiny\ncriteria: [AC-01, AC-02]\nentry_points: {say: bin/say}\n"
                                         "checkers: {loud: checkers/loud}\n")
    (hidden / "scenarios").mkdir()
    (hidden / "scenarios" / "a.yaml").write_text("id: a\ncriteria: [AC-01]\nsteps: [{run: say, expect: {exit: 0}}]\n")
    (hidden / "scenarios" / "b.yaml").write_text(
        "id: b\ncriteria: [AC-02]\nsteps: [{run: say, expect: {stdout: {check: loud}}}]\n")
    card = scorecard.run_suite(loader.load(hidden), build, build_label="x", seed=0, seal=False)
    assert card.criteria == {"AC-01": "met", "AC-02": "not_met"}
    ctx = deliverable(project, tmp_path)
    path = tmp_path / "checked-scorecard.json"
    path.write_text(card.model_dump_json())
    ctx.outputs[("validate", 3)] = {"scorecard": str(path)}
    signal, output = run(ctx, "filter", iteration=3)
    assert signal == "not_passed"
    prompts = [crossing.first_prompt(TICKET, "sh build.sh"),
               crossing.repair_prompt(TICKET, "sh build.sh", crossing.from_run(ctx.signals, ctx.outputs, 3))]
    assert "AC-02: not met (1 of 1 check fails)" in prompts[1]
    for text in (*prompts, json.dumps(output)):
        assert PLANTED not in text and "loud" not in text and "checker" not in text.lower()


ROSE = "The count fell and then rose: the last change undid some of what had been gained."
UNCLEAR = ("The count fell and then stopped. Where a worker makes progress and then cannot find the fault, the "
           "specification is often unclear at the criteria that still stand: read what the worker says below about "
           "what it found unclear.")


def handable(project, tmp_path, totals, ending="exhausted", commit=True):
    """A run whose loop ended without passing: a tested attempt for each total (None: its build failed), then the
    worker's last word. The branch holds a collected commit unless commit is False."""
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "sandboxes"))
    run(ctx, "intake")
    run(ctx, "prepare")
    clone = ctx.folder / "clone.git"
    if commit:
        base = git(project / "origin.git", "rev-parse", "main")
        work = git(clone, "-c", "user.name=w", "-c", "user.email=w@example.invalid", "commit-tree",
                   f"{base}^{{tree}}", "-p", base, "-m", "work")
        gitio.set_branch(clone, "ticket/T-001-1", work)
    for iteration, total in enumerate(totals, start=1):
        if total is None:
            ctx.signals[("validate", iteration)] = "build_failed"
            continue
        ctx.signals[("filter", iteration)] = "not_passed"
        ctx.outputs[("filter", iteration)] = {"verdicts": [
            {"id": "AC-01", "verdict": "met", "failing": 0, "checks": 3},
            {"id": "AC-02", "verdict": "not met", "failing": total, "checks": 21}], "failing_all": total}
    said = tmp_path / "last.md"
    said.write_text("I could not find the fault. The spec does not say what happens at zero.\n")
    last = len(totals) + (1 if ending == "stuck" else 0)
    ctx.outputs[("implement", last)] = {"summary": str(said)}
    ctx.event("stage_started", {"stage": "implement", "iteration": last, "mode": "resumed"})
    ctx.event("stage_finished", {"stage": "implement", "iteration": last, "signal": "done", "output": {},
                                 "duration_s": 20.0, "cost_usd": 0.16})
    ctx.ending = ending
    return ctx


def opened(project) -> list[dict]:
    file = project / "origin.git" / "airlock-pull-requests.json"
    return json.loads(file.read_text()) if file.exists() else []


def why(body: str) -> list[str]:
    part = body.split("## Why this needs a person\n\n")[1]
    return [line for line in part.split("\n## ")[0].splitlines() if line]


def test_hand_back_opens_a_draft_that_says_the_count_fell_and_then_stopped(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5, 5])
    signal, output = run(ctx, "hand_back")
    assert signal == "handed_back" and output == {"number": 1, "url": f"{project.resolve() / 'origin.git'}#1",
                                                  "opened": True, "draft": True}
    (made,) = opened(project)
    assert (made["title"], made["draft"], made["branch"]) == ("[not passing] T-001: Write the thing", True, "ticket/T-001-1")
    body = made["body"]
    assert "| AC-01 | met |" in body and "| AC-02 | not met (5 of 21 checks fail) |" in body
    assert "Write the thing described in `spec/SPEC.md`." in body and "Iterations: 3." in body
    assert why(body) == ["This run did not pass: every attempt was used.",
                         "Checks failing after each tested attempt: 6, 5, 5.", UNCLEAR]
    assert body.index("## Why this needs a person") < body.index("## Worker's summary")
    assert "> I could not find the fault. The spec does not say what happens at zero." in body
    assert git(project / "origin.git", "rev-parse", "ticket/T-001-1") == gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1")


def test_hand_back_of_a_stuck_run_with_a_flat_count_gives_the_trend_and_no_word_on_the_specification(project, tmp_path):
    ctx = handable(project, tmp_path, [5, 5], ending="stuck")
    run(ctx, "hand_back")
    assert why(opened(project)[0]["body"]) == ["This run did not pass: the worker made no new commit twice running.",
                                               "Checks failing after each tested attempt: 5, 5."]


def test_hand_back_with_no_tested_attempt_says_so_and_gives_no_trend(project, tmp_path):
    ctx = handable(project, tmp_path, [None, None])
    run(ctx, "hand_back")
    body = opened(project)[0]["body"]
    assert why(body) == ["This run did not pass: every attempt was used.",
                         "No attempt was tested: no commit that was collected built."]
    assert "| Criterion |" not in body and "Checks failing" not in body


def test_a_handed_back_draft_states_the_size_of_the_commit_its_body_describes(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5], commit=False)
    committed_on_the_ticket_branch(ctx, {"a.txt": "1\n2\n", "b.txt": "1\n"})
    assert run(ctx, "hand_back")[0] == "handed_back"
    (made,) = opened(project)
    assert made["draft"] is True
    assert reviewer_section(made["body"]) == ["This change adds 3 lines and removes 0 lines in 2 files."]


def test_hand_back_with_no_collected_commit_opens_nothing_and_pushes_nothing(project, tmp_path):
    ctx = handable(project, tmp_path, [], ending="stuck", commit=False)
    assert run(ctx, "hand_back") == ("nothing", {})
    assert opened(project) == [] and git(project / "origin.git", "branch", "--format=%(refname:short)") == "main"


def test_hand_back_reuses_the_pull_request_already_open_for_the_branch(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5])
    run(ctx, "hand_back")
    assert run(ctx, "hand_back")[1]["opened"] is False and len(opened(project)) == 1


def test_hand_back_outside_an_exhausted_or_stuck_branch_is_a_misconfiguration(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5])
    ctx.ending = None
    with pytest.raises(Fault) as caught:
        run(ctx, "hand_back")
    assert caught.value.kind == "misconfigured" and opened(project) == []


def test_a_marker_planted_in_a_scorecard_reaches_no_handed_back_pull_request(project, tmp_path):
    ctx = handable(project, tmp_path, [6])
    for iteration in (2, 3):
        planted_card(ctx, tmp_path, iteration)
        run(ctx, "filter", iteration=iteration)
    run(ctx, "hand_back")
    body = opened(project)[0]["body"]
    assert "Checks failing after each tested attempt: 6, 2, 2." in body
    assert PLANTED not in body and "SCN" not in body and "scenario" not in body.lower()


@pytest.mark.parametrize("totals, ending, note", [
    ([6, 5, 4], "exhausted", []),            # still falling when the attempts ran out
    ([6, 5, 4], "stuck", [UNCLEAR]),         # fell, then the worker had nothing more to try
    ([6, 4, 7], "exhausted", [ROSE]),
    ([4, 6], "exhausted", []),                # rose, never fell
    ([6], "exhausted", []),                   # a single tested attempt
    ([6], "stuck", []),
])
def test_the_note_on_the_count_follows_how_it_moved_and_how_the_run_ended(project, tmp_path, totals, ending, note):
    ctx = handable(project, tmp_path, totals, ending=ending)
    run(ctx, "hand_back")
    said = why(opened(project)[0]["body"])
    assert said[1] == f"Checks failing after each tested attempt: {', '.join(map(str, totals))}." and said[2:] == note


@pytest.mark.parametrize("after, line", [
    ("build_failed", "The commit on the branch did not build: the table and the counts above are for an earlier "
                     "commit, the last that was tested."),
    (None, "The commit on the branch was not tested: the table and the counts above are for an earlier commit, the "
           "last that was tested."),
])
def test_a_branch_tip_collected_after_the_last_tested_attempt_is_said_not_to_be_the_one_described(
        project, tmp_path, after, line):
    ctx = handable(project, tmp_path, [6])
    ctx.signals[("collect", 2)] = "new_commit"
    if after is not None:
        ctx.signals[("validate", 2)] = after
    run(ctx, "hand_back")
    assert why(opened(project)[0]["body"])[-1] == line


def test_a_branch_tip_that_was_tested_gets_no_such_line(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5])
    ctx.signals[("collect", 1)] = ctx.signals[("collect", 2)] = "new_commit"
    ctx.signals[("collect", 3)] = "no_commit"
    run(ctx, "hand_back")
    assert not any("commit on the branch" in line for line in why(opened(project)[0]["body"]))


def test_a_forge_that_fails_inside_hand_back_raises_its_fault_and_opens_nothing(project, tmp_path, monkeypatch):
    ctx = handable(project, tmp_path, [6, 5])

    def down(*args, **kwargs):
        raise Fault("forge_unreachable", "push: no route")

    monkeypatch.setattr(ctx.services.forge, "push", down)
    with pytest.raises(Fault) as caught:
        run(ctx, "hand_back")
    assert caught.value.kind == "forge_unreachable" and opened(project) == []


@pytest.mark.parametrize("broken", [{"verdicts": "AC-01"}, {"verdicts": [{"id": "AC 01", "verdict": "met"}]},
                                    {"verdicts": [["AC-01"]]}, {"verdicts": [{"id": "AC-01", "verdict": "not met",
                                     "failing": 2.5, "checks": 3}], "failing_all": 2}])
@pytest.mark.parametrize("stage", ["deliver", "hand_back"])
def test_a_recorded_filter_output_that_cannot_be_read_is_a_misconfiguration_not_a_crash(project, tmp_path, stage, broken):
    ctx = deliverable(project, tmp_path) if stage == "deliver" else handable(project, tmp_path, [6])
    last = max(i for s, i in ctx.outputs if s == "filter")
    ctx.outputs[("filter", last)] = broken
    with pytest.raises(Fault) as caught:
        run(ctx, stage)
    assert caught.value.kind == "misconfigured" and "cannot be read" in caught.value.detail
    assert opened(project) == []


def test_a_gate_id_that_is_not_plain_is_not_called_too_many_checks(project, tmp_path):
    ctx = make_context(project)
    run(ctx, "intake")
    ctx.outputs[("intake", 0)]["gate"] = ["AC-01", "AC 02"]
    card_with(ctx, tmp_path, {"AC-01": "met", "AC 02": "met"}, [])
    with pytest.raises(Fault) as caught:
        run(ctx, "filter", iteration=1)
    assert "plain" in caught.value.detail and "more checks" not in caught.value.detail


def test_the_planted_marker_reaches_no_prompt_made_by_the_implement_stage(project, tmp_path):
    from airlock_engine.stages import implement
    ctx = deliverable(project, tmp_path)
    for iteration in (3, 4):
        planted_card(ctx, tmp_path, iteration)
        run(ctx, "filter", iteration=iteration)
    ctx.iteration, ctx.seq = 5, ctx.ledger.next_seq(ctx.run_id)
    implement.given(ctx, StageNode("implement"))
    text = ctx.plan["text"]
    assert "AC-02: not met (2 of 2 checks fail)" in text and "After the attempt before this one, 2 failed." in text
    assert PLANTED not in text and "SCN" not in text and "scenario" not in text.lower()


def test_the_planted_marker_reaches_no_prompt_of_a_round_after_feedback_and_the_feedback_does(project, tmp_path):
    from airlock_engine.stages import implement
    ctx = deliverable(project, tmp_path)
    planted_card(ctx, tmp_path, 3)
    run(ctx, "filter", iteration=3)
    ctx.rounds, ctx.feedback = [1, 4], ((2, "Read section 4 again.\n"),)
    for iteration in (4, 5):
        if iteration == 5:
            planted_card(ctx, tmp_path, 4)
            run(ctx, "filter", iteration=4)
        ctx.iteration, ctx.seq = iteration, ctx.ledger.next_seq(ctx.run_id)
        implement.given(ctx, StageNode("implement"))
        text = ctx.plan["text"]
        assert "### Round 2\n\nRead section 4 again." in text and "AC-02: not met (2 of 2 checks fail)" in text
        assert PLANTED not in text and "SCN" not in text and "scenario" not in text.lower()


def test_nothing_about_size_or_the_review_size_reaches_a_worker(project, tmp_path):
    from airlock_engine.stages import implement
    with_review_size(project, 987654)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"a.txt": "\n".join(map(str, range(4321))) + "\n"})
    for iteration in (3, 4):
        planted_card(ctx, tmp_path, iteration)
        run(ctx, "filter", iteration=iteration)
    ctx.rounds, ctx.feedback = [1, 4], ((2, "Read section 4 again.\n"),)
    texts = []
    for iteration in (4, 5):
        ctx.iteration, ctx.seq = iteration, ctx.ledger.next_seq(ctx.run_id)
        implement.given(ctx, StageNode("implement"))
        texts.append(json.dumps(ctx.plan, default=str))
    assert "AC-02: not met" in texts[1]
    for text in texts:
        assert "987654" not in text and "4321" not in text and "review" not in text.lower()
        assert "added lines" not in text and "lines in" not in text


def test_a_round_after_feedback_with_nothing_known_before_still_gets_the_repair_prompt(project, tmp_path):
    from airlock_engine.stages import implement
    ctx = deliverable(project, tmp_path)
    ctx.rounds, ctx.feedback = [1, 7], ((2, "Read section 4 again.\n"),)
    ctx.iteration, ctx.seq = 7, ctx.ledger.next_seq(ctx.run_id)
    implement.given(ctx, StageNode("implement"))
    assert "Read section 4 again." in ctx.plan["text"] and crossing.NOTHING_BEFORE in ctx.plan["text"]


def test_a_handed_back_draft_after_feedback_has_the_owner_s_words_and_a_trend_for_each_round(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5, 4, None, 3, 3])
    ctx.rounds, ctx.feedback = [1, 4], ((2, "Section 4 now says what zero means.\n"),)
    run(ctx, "hand_back")
    body = opened(project)[0]["body"]
    assert "## Feedback from the owner\n\n### Round 2\n\nSection 4 now says what zero means.\n" in body
    assert why(body) == ["This run did not pass: every attempt was used.",
                         "Checks failing after each tested attempt in round 1: 6, 5, 4.",
                         "Checks failing after each tested attempt in round 2: 3, 3."]
    assert body.index("## Feedback from the owner") < body.index("## Why this needs a person")


def test_a_round_with_no_tested_attempt_says_so_in_its_own_line(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5, None])
    ctx.rounds, ctx.feedback = [1, 3], ((2, "Try again.\n"),)
    run(ctx, "hand_back")
    assert why(opened(project)[0]["body"])[1:] == ["Checks failing after each tested attempt in round 1: 6, 5.",
                                                   "No attempt was tested in round 2."]


class Piped(forge.Local):
    """The local forge, with a pipeline as a GitLab lane's would answer, and a count of what it was asked."""

    def __init__(self, answer, *, fail_rewrite=None):
        super().__init__(sleep=lambda seconds: None)
        self.answer, self.fail_rewrite = answer, fail_rewrite
        self.asked: list[tuple] = []
        self.requests = 0
        self.order: list[str] = []

    def pipeline_for(self, name, branch, commit):
        self.asked.append((name, branch, commit))
        self.order.append("pipeline")
        return self.answer

    def pipeline_address(self, name, url):
        # As a GitLab lane on gitlab.com for the project g/p would judge it.
        return forge.GitLab().pipeline_address("g/p", url)

    def pull_request(self, *args, **kwargs):
        self.requests += 1
        self.order.append("pull_request")
        if self.fail_rewrite is not None and self.requests > 1:
            raise self.fail_rewrite
        return super().pull_request(*args, **kwargs)


def piped_deliver(project, tmp_path, answer, **kwargs):
    ctx = deliverable(project, tmp_path)
    ctx.services = dataclasses.replace(ctx.services, forge=Piped(answer, **kwargs))
    return ctx


def pipeline_events(ctx) -> list[dict]:
    return [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "pipeline"]


def test_deliver_asks_for_one_pipeline_after_the_pull_request_and_writes_its_address_under_the_verdicts(project,
                                                                                                         tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True})
    signal, output = run(ctx, "deliver")
    tip = gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1")
    assert signal == "delivered" and output["opened"] is True
    assert ctx.services.forge.asked == [(str(project.resolve() / "origin.git"), "ticket/T-001-1", tip)]
    assert ctx.services.forge.requests == 2
    assert pipeline_events(ctx) == [{"commit": tip, "url": "https://gitlab.com/g/p/-/pipelines/5", "started": True}]
    assert "| AC-02 | met |\n\nPipeline: https://gitlab.com/g/p/-/pipelines/5\n\nIterations: 2." in pull_request_body(project)


def test_a_pipeline_that_was_not_started_is_said_so_with_its_reason(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": None, "why": forge.PIPELINE_WHY["refused"]})
    assert run(ctx, "deliver")[0] == "delivered"
    assert f"Pipeline: not started ({forge.PIPELINE_WHY['refused']})" in pull_request_body(project)


def test_a_lane_whose_forge_starts_no_pipeline_writes_the_body_it_always_wrote_once(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, None)
    run(ctx, "deliver")
    assert ctx.services.forge.requests == 1 and pipeline_events(ctx) == []
    assert "Pipeline" not in pull_request_body(project)


def test_a_resumed_delivery_does_not_ask_for_a_pipeline_again_for_the_same_commit(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True})
    run(ctx, "deliver")
    run(ctx, "deliver")
    assert len(ctx.services.forge.asked) == 1 and len(pipeline_events(ctx)) == 1
    assert "Pipeline: https://gitlab.com/g/p/-/pipelines/5" in pull_request_body(project)


@pytest.mark.parametrize("failure", [Fault("forge_unreachable", "the pull request: down"), forge.ForgeError("odd")])
def test_a_body_rewrite_that_fails_after_the_pipeline_does_not_fail_the_delivery(project, tmp_path, failure):
    ctx = piped_deliver(project, tmp_path, {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True},
                        fail_rewrite=failure)
    signal, output = run(ctx, "deliver")
    assert signal == "delivered" and output["number"] == 1 and len(pipeline_events(ctx)) == 1
    assert "Pipeline" not in pull_request_body(project)
    assert [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "pipeline_line"] == [{"written": False}]


def test_a_handed_back_draft_asks_for_no_pipeline(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5, 5])
    ctx.services = dataclasses.replace(ctx.services, forge=Piped({"url": "x", "started": True}))
    assert run(ctx, "hand_back")[0] == "handed_back"
    assert ctx.services.forge.asked == [] and pipeline_events(ctx) == [] and opened(project)[0]["draft"] is True


def test_a_reason_not_in_airlock_s_own_list_never_reaches_the_body(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": None, "why": "the forge says: secret words"})
    run(ctx, "deliver")
    assert "Pipeline: not known (the reason is not known)" in pull_request_body(project)
    assert "secret" not in pull_request_body(project)



def test_the_pipeline_is_asked_for_only_after_the_pull_request_is_open_and_ready(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": "https://gitlab.com/g/p/-/pipelines/5", "started": True})
    run(ctx, "deliver")
    assert ctx.services.forge.order == ["pull_request", "pipeline", "pull_request"]


@pytest.mark.parametrize("url", [5, ["https://gitlab.com/g/p/-/pipelines/5"], "https://gitlab.com/x)[click](https://e.example/)",
                                 "https://gitlab.com/g/other/-/pipelines/5", "https://gitlab.com/g/p/-/pipelines/5x"])
def test_an_address_that_is_not_one_airlock_makes_never_reaches_the_body_even_from_the_ledger(project, tmp_path, url):
    ctx = piped_deliver(project, tmp_path, None)
    tip = gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1")
    ctx.event("pipeline", {"commit": tip, "url": url, "started": True})
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert "Pipeline: not known (the reason is not known)" in body and "click" not in body and "other" not in body
    assert ctx.services.forge.asked == []


def test_when_gitlab_could_not_be_asked_the_body_says_not_known_rather_than_not_started(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, {"url": None, "why": forge.PIPELINE_WHY["unasked"]})
    run(ctx, "deliver")
    assert f"Pipeline: not known ({forge.PIPELINE_WHY['unasked']})" in pull_request_body(project)


def test_a_recorded_reason_beside_an_address_airlock_did_not_make_is_not_written(project, tmp_path):
    ctx = piped_deliver(project, tmp_path, None)
    tip = gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1")
    ctx.event("pipeline", {"commit": tip, "url": "https://evil.example/x", "why": forge.PIPELINE_WHY["refused"]})
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert "Pipeline: not known (the reason is not known)" in body and "evil" not in body


# pipelines: gate. deliver writes the gate's own green pipeline and starts none; hand_back says a red last one.
def as_gate(ctx):
    lane = ctx.lane
    ctx.lane = lane.model_copy(update={"repo": lane.repo.model_copy(update={"pipelines": "gate"})})
    return ctx


def gate_output(ctx, iteration, state, number=9):
    return {"pipeline": number, "url": f"https://gitlab.com/g/p/-/pipelines/{number}",
            "commit": gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1"), "state": state}


def test_deliver_under_gate_writes_the_gates_green_pipeline_and_starts_no_second_one(project, tmp_path):
    ctx = as_gate(piped_deliver(project, tmp_path, {"url": "https://gitlab.com/g/p/-/pipelines/77", "started": True}))
    ctx.signals[("pipeline", 2)], ctx.outputs[("pipeline", 2)] = "passed", gate_output(ctx, 2, "success")
    assert run(ctx, "deliver")[0] == "delivered"
    assert ctx.services.forge.asked == [] and pipeline_events(ctx) == []
    body = pull_request_body(project)
    assert "Pipeline: https://gitlab.com/g/p/-/pipelines/9\n" in body and "/77" not in body


def test_deliver_under_gate_writes_no_address_it_did_not_make(project, tmp_path):
    ctx = as_gate(piped_deliver(project, tmp_path, None))
    output = gate_output(ctx, 2, "success") | {"url": "https://evil.example.com/g/p/-/pipelines/9"}
    ctx.signals[("pipeline", 2)], ctx.outputs[("pipeline", 2)] = "passed", output
    run(ctx, "deliver")
    assert "evil" not in pull_request_body(project) and ctx.services.forge.asked == []


def red_hand_back(project, tmp_path, totals=(0, 0)):
    ctx = as_gate(handable(project, tmp_path, list(totals)))
    ctx.services = dataclasses.replace(ctx.services, forge=Piped(None))
    for iteration in range(1, len(totals) + 1):
        ctx.signals[("filter", iteration)] = "passed"
        ctx.signals[("pipeline", iteration)] = "failed"
        ctx.outputs[("pipeline", iteration)] = gate_output(ctx, iteration, "failed", 8 + iteration) | {"jobs": []}
    return ctx


def test_a_run_handed_back_after_a_red_last_pipeline_says_so_in_the_body(project, tmp_path):
    ctx = red_hand_back(project, tmp_path)
    assert run(ctx, "hand_back")[0] == "handed_back"
    (made,) = opened(project)
    assert made["draft"] is True
    assert "The last pipeline failed: https://gitlab.com/g/p/-/pipelines/10." in why(made["body"])
    assert "/pipelines/9" not in made["body"]


def test_a_hand_back_whose_last_attempt_ran_no_pipeline_says_nothing_of_one(project, tmp_path):
    ctx = red_hand_back(project, tmp_path)
    ctx.signals[("filter", 3)] = "not_passed"
    ctx.outputs[("filter", 3)] = ctx.outputs[("filter", 2)]
    run(ctx, "hand_back")
    assert "pipeline" not in pull_request_body(project).lower()


def test_a_hand_back_never_writes_a_red_pipeline_address_it_did_not_make(project, tmp_path):
    ctx = red_hand_back(project, tmp_path)
    ctx.outputs[("pipeline", 2)]["url"] = "https://evil.example.com/x"
    run(ctx, "hand_back")
    assert "evil" not in pull_request_body(project) and "The last pipeline failed" not in pull_request_body(project)


def test_after_feedback_with_no_new_commit_a_gate_run_whose_last_pipeline_was_red_is_handed_back_as_a_draft(project,
                                                                                                          tmp_path):
    ctx = red_hand_back(project, tmp_path)
    ctx.rounds, ctx.feedback = [1, 3], ((2, "Look again.\n"),)
    run(ctx, "hand_back")
    (made,) = opened(project)
    assert made["draft"] is True and made["title"].startswith("[not passing]")


# pipelines: gate on GitHub: one line for each run the push started, each address airlock's own.
class HubPiped(Piped):
    def pipeline_address(self, name, url):
        return forge.GitHub().pipeline_address("o/r", url)


RUN_URL = "https://github.com/o/r/actions/runs/%d"


def as_github_gate(ctx):
    as_gate(ctx)
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"forge": "github", "name": "o/r"})})
    ctx.services = dataclasses.replace(ctx.services, forge=HubPiped(None))
    return ctx


def github_gate_output(ctx, state, runs=(11, 12), red=()):
    return {"runs": list(runs), "urls": [RUN_URL % n for n in runs], "red": [RUN_URL % n for n in red],
            "commit": gitio.rev(ctx.folder / "clone.git", "ticket/T-001-1"), "state": state}


def deliver_github(project, tmp_path, output):
    ctx = deliverable(project, tmp_path)
    lane = ctx.lane
    as_github_gate(ctx)
    # The local forge still holds the branch: only the lane's word for the forge and the addresses are GitHub's.
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"name": lane.repo.name})})
    ctx.signals[("pipeline", 2)], ctx.outputs[("pipeline", 2)] = "passed", output(ctx)
    return ctx


def test_a_github_gate_delivery_has_one_pipeline_line_per_run(project, tmp_path):
    ctx = deliver_github(project, tmp_path, lambda ctx: github_gate_output(ctx, "success"))
    assert run(ctx, "deliver")[0] == "delivered"
    assert ctx.services.forge.asked == [] and pipeline_events(ctx) == []
    body = pull_request_body(project)
    assert f"| AC-02 | met |\n\nPipeline: {RUN_URL % 11}\n\nPipeline: {RUN_URL % 12}\n\nIterations:" in body


def test_a_github_gate_delivery_writes_no_line_when_any_address_is_not_airlocks_own(project, tmp_path):
    def output(ctx):
        made = github_gate_output(ctx, "success")
        made["urls"][1] = "https://evil.example.com/o/r/actions/runs/12"
        return made
    ctx = deliver_github(project, tmp_path, output)
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert "evil" not in body and "Pipeline:" not in body


def test_a_handed_back_github_run_names_each_red_run(project, tmp_path):
    ctx = red_hand_back(project, tmp_path)
    name = ctx.lane.repo.name
    as_github_gate(ctx)
    ctx.lane = ctx.lane.model_copy(update={"repo": ctx.lane.repo.model_copy(update={"name": name})})
    ctx.outputs[("pipeline", 2)] = github_gate_output(ctx, "failed", (11, 12, 13), (11, 13)) | {"jobs": []}
    run(ctx, "hand_back")
    (made,) = opened(project)
    assert f"The last pipeline failed: {RUN_URL % 11}, {RUN_URL % 13}." in why(made["body"])
    assert RUN_URL % 12 not in made["body"]


def test_with_host_images_prepare_names_the_images_from_the_host(project, tmp_path, monkeypatch):
    from engine_helpers import with_host_images
    with_host_images(project, monkeypatch, base_arg="BASE_IMAGE")
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    signal, output = run(ctx, "prepare")
    assert signal == "ready" and output["lane_images"] == {"dev": "airlock-layer:dev", "run": "airlock-layer:run"}


def test_with_host_images_the_body_has_no_line_about_a_changed_image_definition(project, tmp_path, monkeypatch):
    from engine_helpers import with_host_images
    with_host_images(project, monkeypatch)
    ctx = deliverable(project, tmp_path)
    committed_on_the_ticket_branch(ctx, {"host-images/dev.Dockerfile": "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\nRUN x\n"})
    run(ctx, "deliver")
    assert "image definition" not in pull_request_body(project)


def with_branch_template(project, template: str) -> None:
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(
        "    graph:      default\n", f'    footprint:  {{branch: "{template}"}}\n    graph:      default\n', 1))


def test_without_a_template_the_branch_is_ticket_slash_run_id(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    assert run(ctx, "prepare")[1]["branch"] == f"ticket/{ctx.run_id}"


def test_the_ticket_branch_follows_the_lanes_template(project, tmp_path):
    with_branch_template(project, "feature/{ticket}-{counter}")
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    assert run(ctx, "prepare")[1]["branch"] == "feature/T-001-1"


def test_the_counter_is_the_runs_number_for_that_ticket(project, tmp_path):
    with_branch_template(project, "feature/{ticket}-{counter}")
    first = make_context(project, sandboxes=FakeSandboxes(tmp_path / "one"))
    second = make_context(project, sandboxes=FakeSandboxes(tmp_path / "two"))   # the same ledger
    assert first.run_id != second.run_id
    assert run(second, "prepare")[1]["branch"] == "feature/T-001-2"


def plain(project, extra: str = "") -> None:
    (project / "lanes.yaml").write_text((project / "lanes.yaml").read_text().replace(
        "    graph:      default\n", f"    footprint:  {{body: plain{extra}}}\n    graph:      default\n", 1))


TOOL_WORDS = ("airlock", "worker", "Opened by", "| Criterion", "AC-01", "AC-02", "hidden", "checks fail")


def holds_no_tool_words(text: str) -> None:
    for word in TOOL_WORDS:
        assert word.casefold() not in text.casefold(), word


def test_a_plain_body_on_a_passed_run_holds_no_tool_name_no_criterion_id_and_no_table(project, tmp_path):
    plain(project)
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    body = pull_request_body(project)
    holds_no_tool_words(body)
    assert "Acceptance: passed (2 of 2)." in body and "Write the thing described in `spec/SPEC.md`." in body
    assert "## Notes from the author\n\n> Wrote the thing. The spec does not say what happens at zero." in body


def test_a_plain_body_keeps_the_size_line(project, tmp_path):
    plain(project)
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    assert "## For the reviewer\n\nThis change adds" in pull_request_body(project)


def test_a_plain_body_has_no_opened_by_line(project, tmp_path):
    plain(project)
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    assert "Opened by" not in pull_request_body(project) and ctx.run_id not in pull_request_body(project)


def test_deliver_takes_draft_off_a_ready_pull_requests_title(project, tmp_path):
    plain(project)
    ctx = deliverable(project, tmp_path)
    run(ctx, "deliver")
    (made,) = opened(project)
    assert made["title"] == "T-001: Write the thing" and made["draft"] is False


def test_a_plain_body_on_a_handed_back_run_holds_no_tool_name_no_criterion_id_and_no_table(project, tmp_path):
    plain(project)
    ctx = handable(project, tmp_path, [6, 5, 5])
    run(ctx, "hand_back")
    (made,) = opened(project)
    holds_no_tool_words(made["body"])
    assert "Acceptance: not passing (1 of 2 met)." in made["body"]


def test_a_handed_back_plain_title_is_draft_and_the_title(project, tmp_path):
    plain(project)
    ctx = handable(project, tmp_path, [6, 5])
    run(ctx, "hand_back")
    (made,) = opened(project)
    assert (made["title"], made["draft"]) == ("Draft: T-001: Write the thing", True)


def test_a_plain_hand_back_section_has_no_per_attempt_counts_of_failing_checks(project, tmp_path):
    plain(project)
    ctx = handable(project, tmp_path, [6, 5, 4])
    run(ctx, "hand_back")
    assert why(opened(project)[0]["body"]) == ["This run did not pass: every attempt was used.", "Attempts tested: 3."]


def test_a_plain_hand_back_of_a_stuck_run_names_no_worker(project, tmp_path):
    plain(project)
    ctx = handable(project, tmp_path, [5, 5], ending="stuck")
    run(ctx, "hand_back")
    assert why(opened(project)[0]["body"]) == ["This run did not pass: no new commit was made twice running.",
                                               "Attempts tested: 2."]


def test_a_plain_feedback_section_names_no_tool_and_gives_no_counts(project, tmp_path):
    plain(project)
    ctx = handable(project, tmp_path, [6, 5, 4, None, 3, 3])
    ctx.rounds, ctx.feedback = [1, 4], ((2, "Section 4 now says what zero means.\n"),)
    run(ctx, "hand_back")
    body = opened(project)[0]["body"]
    holds_no_tool_words(body)
    assert "## Feedback\n\nRound 2.\n\nSection 4 now says what zero means.\n" in body
    assert why(body) == ["This run did not pass: every attempt was used.", "Attempts tested: 5."]


def test_a_listed_word_or_criterion_id_in_the_workers_summary_is_replaced_with_removed(project, tmp_path):
    plain(project, ", words: [airlock], criteria: true")
    ctx = deliverable(project, tmp_path)
    Path(ctx.outputs[("implement", 2)]["summary"]).write_text("Airlock said AC-01 met, AC-010 is not a thing.\n")
    run(ctx, "deliver")
    body = pull_request_body(project)
    assert "> [removed] said [removed] met, AC-010 is not a thing." in body


def test_the_ledger_records_how_many_times_the_summary_was_redacted_and_not_the_words(project, tmp_path):
    plain(project, ", words: [airlock], criteria: true")
    ctx = deliverable(project, tmp_path)
    Path(ctx.outputs[("implement", 2)]["summary"]).write_text("Airlock said AC-01 met.\n")
    run(ctx, "deliver")
    (redacted,) = [e.body for e in ctx.ledger.events(ctx.run_id) if e.kind == "summary_redacted"]
    assert redacted == {"count": 2}


def test_without_footprint_the_body_and_title_are_as_before(project, tmp_path):
    ctx = handable(project, tmp_path, [6, 5, 5])
    run(ctx, "hand_back")
    (made,) = opened(project)
    assert made["title"] == "[not passing] T-001: Write the thing"
    assert "| AC-02 | not met (5 of 21 checks fail) |" in made["body"] and "Opened by airlock" in made["body"]
    assert "Checks failing after each tested attempt: 6, 5, 5." in made["body"]


def test_the_counter_steps_past_a_branch_the_forge_already_has(project, tmp_path):
    with_branch_template(project, "feature/{ticket}-{counter}")
    seed = project.parent / "seed"
    git(seed, "push", "-q", str(project / "origin.git"), "main:refs/heads/feature/T-001-1")
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    assert run(ctx, "prepare")[1]["branch"] == "feature/T-001-2"


def test_without_a_template_prepare_does_not_read_the_ticket(project, tmp_path):
    ctx = make_context(project, sandboxes=FakeSandboxes(tmp_path / "boxes"))
    (project / "tickets" / "T-001.md").write_text("not a ticket")
    assert run(ctx, "prepare")[1]["branch"] == f"ticket/{ctx.run_id}"
