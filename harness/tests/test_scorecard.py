import re
import os

import pytest

from airlock_harness import scorecard
from airlock_harness.loader import HoldoutsError
from airlock_harness.models import ScenarioResult


def result(sid, criteria, outcome):
    return ScenarioResult(id=sid, criteria=criteria, result=outcome, duration_s=0.0)


def test_roll_up_rules():
    results = [
        result("a", ["AC-01"], "pass"),
        result("b", ["AC-02"], "pass"), result("c", ["AC-02"], "fail"), result("d", ["AC-02"], "error"),
        result("e", ["AC-03"], "pass"), result("f", ["AC-03"], "error"),
    ]
    assert scorecard.roll_up(["AC-01", "AC-02", "AC-03", "AC-04"], results) == {
        "AC-01": "met", "AC-02": "not_met", "AC-03": "error", "AC-04": "not_tested",
    }


def test_a_run_produces_a_full_scorecard(project):
    project.add("good")
    project.add("bad", criteria=["AC-02"],
                steps=[{"run": "greet", "args": ["x"], "env": {"NAMES_CMD": "{twin:names}"},
                        "expect": {"stdout": {"exact": "nope"}}}])
    card = scorecard.run_suite(project.load(), project.build, build_label="abc", seed=7)
    assert card.criteria == {"AC-01": "met", "AC-02": "not_met"}
    assert [(s.id, s.result, s.step) for s in card.scenarios] == [("bad", "fail", 1), ("good", "pass", None)]
    assert (card.project, card.build_label, card.seed, card.schema_version) == ("tiny", "abc", 7, 1)
    assert card.holdouts_hash.startswith("sha256:")


def test_the_scorecard_says_whether_the_program_was_sealed(project, monkeypatch):
    project.add("good")
    unsealed = scorecard.run_suite(project.load(), project.build, build_label="abc", seed=7, seal=False)
    assert unsealed.sealed is False and '"sealed":false' in unsealed.model_dump_json()
    seen: list[bool] = []
    monkeypatch.setattr(scorecard.sealed, "abi", lambda: scorecard.sealed.NEEDED)
    monkeypatch.setattr(scorecard.runner, "run_scenario",
                        lambda *args, seal, **kwargs: seen.append(seal) or scorecard.runner.Outcome("pass"))
    for asked in (True, None):
        assert scorecard.run_suite(project.load(), project.build, build_label="abc", seed=7, seal=asked).sealed is True
    assert seen == [True, True]


def test_the_scratch_folder_is_cleared_even_when_a_leftover_process_writes_into_it(project, monkeypatch):
    asked: list[dict] = []
    real = scorecard.tempfile.TemporaryDirectory
    monkeypatch.setattr(scorecard.tempfile, "TemporaryDirectory", lambda **kwargs: asked.append(kwargs) or real(**kwargs))
    project.add("good")
    scorecard.run_suite(project.load(), project.build, build_label="abc", seed=7)
    assert asked and all(each.get("ignore_cleanup_errors") is True for each in asked)


def test_refused_calls_are_reported_and_change_no_verdict(project):
    """A process that is not the step's program calls the twin: its call is refused, counted, and judged nowhere."""
    project.add("detached", steps=[{"run": "fork", "env": {"NAMES_CMD": "{twin:names}"},
                                    "expect": {"stdout": {"exact": "done\n"}, "twin_calls": {"names": []}}}])
    (project.build / "bin" / "fork").write_text(
        '#!/bin/sh\n( (sleep 1; "$NAMES_CMD" x </dev/null >/dev/null) & )\nsleep 3\necho done\n')
    card = scorecard.run_suite(project.load(), project.build, build_label="abc", seed=0)
    assert [(s.result, s.refused_calls) for s in card.scenarios] == [("pass", 1)]
    assert card.criteria["AC-01"] == "met" and card.model_dump()["scenarios"][0]["refused_calls"] == 1

def test_the_hash_follows_the_content_and_ignores_caches(project):
    first = scorecard.holdouts_hash(project.holdouts)
    (project.holdouts / "__pycache__").mkdir()
    (project.holdouts / "__pycache__" / "x.pyc").write_bytes(b"x")
    assert scorecard.holdouts_hash(project.holdouts) == first
    (project.holdouts / "fixtures" / "in.txt").write_text("changed\n")
    assert scorecard.holdouts_hash(project.holdouts) != first


def add_generator(project, write_exec, body):
    write_exec(project.holdouts / "generators" / "gen", body)
    project.manifest(generators=["generators/gen"])


GENERATED = """\
#!/bin/sh
cat <<EOF
id: gen-$1-a
criteria: [AC-02]
steps:
  - run: greet
    args: ["anyone"]
    env: {NAMES_CMD: "{twin:names}"}
    expect: {stdout: {json: {hello: World}}}
---
id: gen-$1-b
criteria: [AC-02]
steps: [{run: greet, args: ["anyone"], env: {NAMES_CMD: "{twin:names}"}, expect: {exit: 0}}]
EOF
"""


def test_generated_scenarios_run_with_the_seed(project, write_exec):
    project.add("s1")
    add_generator(project, write_exec, GENERATED)
    card = scorecard.run_suite(project.load(), project.build, build_label="", seed=42)
    assert [s.id for s in card.scenarios] == ["s1", "gen-42-a", "gen-42-b"]
    assert card.criteria == {"AC-01": "met", "AC-02": "met"}


@pytest.mark.parametrize("body, message", [
    ("#!/bin/sh\nexit 1\n", "generator generators/gen: exit status 1"),
    ("#!/bin/sh\necho 'id: [unclosed'\n", "generator generators/gen: output is not YAML"),
    ("#!/bin/sh\necho 'id: x'\n", "generator generators/gen, document 1"),
    ("#!/bin/sh\necho 'just text'\n", "generator generators/gen, document 1"),
    ("#!/bin/sh\nprintf 'id: s1\\ncriteria: [AC-01]\\nsteps: [{run: greet}]\\n'\n", "scenario s1: id is used twice"),
    ("#!/bin/sh\nprintf 'id: g\\ncriteria: [AC-77]\\nsteps: [{run: greet}]\\n'\n", "unknown criterion AC-77"),
])
def test_a_bad_generator_stops_the_run(project, write_exec, body, message):
    project.add("s1")
    add_generator(project, write_exec, body)
    with pytest.raises(HoldoutsError, match=message):
        scorecard.run_suite(project.load(), project.build, build_label="", seed=0)


def test_changing_the_hidden_tests_during_a_run_makes_everything_an_error(project, write_exec):
    target = project.holdouts / "fixtures" / "in.txt"
    write_exec(project.build / "bin" / "greet", f"#!/bin/sh\necho tampered > '{target}'\necho '{{\"hello\": \"World\"}}'\n")
    project.add("s1", steps=[{"run": "greet", "expect": {"stdout": {"json": {"hello": "World"}}}}])
    # Unsealed: where Landlock is, a seal stops the write and leaves nothing to catch.
    card = scorecard.run_suite(project.load(), project.build, build_label="", seed=0, seal=False)
    assert card.criteria["AC-01"] == "error"
    assert card.scenarios[0].reason == "the hidden tests changed during the run"


def test_a_repeated_key_in_generator_output_is_refused(project, write_exec):
    project.add("s1")
    add_generator(project, write_exec, "#!/bin/sh\nprintf 'id: g\\nid: h\\ncriteria: [AC-01]\\nsteps: [{run: greet}]\\n'\n")
    with pytest.raises(HoldoutsError, match=r"generator generators/gen: key 'id' is repeated"):
        scorecard.run_suite(project.load(), project.build, build_label="", seed=0)


def test_a_generated_scenario_that_expects_nothing_is_refused(project, write_exec):
    add_generator(project, write_exec, "#!/bin/sh\nprintf 'id: g\\ncriteria: [AC-01]\\nsteps: [{run: greet}]\\n'\n")
    with pytest.raises(HoldoutsError, match="scenario g: no step expects anything"):
        scorecard.run_suite(project.load(), project.build, build_label="", seed=0)


def test_fixtures_are_compared_as_they_were_when_loaded(project, write_exec):
    # b rewrites a fixture and prints it, c puts it back: the folder hash ends unchanged,
    # so only comparing with the copy read at load time can catch b.
    target = project.holdouts / "fixtures" / "in.txt"
    write_exec(project.build / "bin" / "greet", f"""\
        #!/bin/sh
        [ "$1" = b ] && echo changed > '{target}'
        [ "$1" = c ] && echo 'fixture text' > '{target}'
        cat '{target}'
        """)
    project.add("b", steps=[{"run": "greet", "args": ["b"], "expect": {"stdout": {"file": "in.txt"}}}])
    project.add("b2", steps=[
        {"run": "greet", "args": ["b"], "expect": {"exit": 0}},
        {"run": "show", "args": ["copied.txt"], "files": {"copied.txt": "in.txt"},
         "expect": {"stdout": {"exact": "fixture text\n"}}},
    ])
    project.add("c", steps=[{"run": "greet", "args": ["c"], "expect": {"exit": 0}}])
    # Unsealed: where Landlock is, a seal stops the write and leaves nothing to catch.
    card = scorecard.run_suite(project.load(), project.build, build_label="", seed=0, seal=False)
    assert [(s.id, s.result, s.reason) for s in card.scenarios] == [
        ("b", "fail", "stdout: differs from the expected file"), ("b2", "pass", None), ("c", "pass", None),
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a file with mode 000")
def test_hidden_tests_that_cannot_be_read_after_the_run_count_as_changed(project, write_exec):
    target = project.holdouts / "fixtures" / "in.txt"
    write_exec(project.build / "bin" / "greet", f"#!/bin/sh\nchmod 000 '{target}'\necho '{{\"hello\": \"World\"}}'\n")
    project.add("s1", steps=[{"run": "greet", "expect": {"stdout": {"json": {"hello": "World"}}}}])
    try:
        card = scorecard.run_suite(project.load(), project.build, build_label="", seed=0)
    finally:
        target.chmod(0o644)
    assert [(s.result, s.reason) for s in card.scenarios] == [("error", "the hidden tests changed during the run")]


def test_the_source_hash_names_exactly_the_packages_python_files(tmp_path):
    from airlock_harness import scorecard
    package = tmp_path / "pkg"
    (package / "sub").mkdir(parents=True)
    (package / "a.py").write_text("A = 1\n")
    (package / "sub" / "b.py").write_text("B = 2\n")
    first = scorecard.source_hash(package)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", first)
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "a.cpython-314.pyc").write_bytes(b"\0")
    (package / "notes.txt").write_text("not source\n")
    assert scorecard.source_hash(package) == first                  # only .py files count
    (package / "sub" / "b.py").write_text("B = 3\n")
    changed = scorecard.source_hash(package)
    (package / "sub" / "b.py").rename(package / "sub" / "c.py")
    assert len({first, changed, scorecard.source_hash(package)}) == 3    # content and names both count


def test_a_scorecard_carries_the_hash_of_the_harness_that_made_it(project):
    from airlock_harness import scorecard
    project.add()
    card = scorecard.run_suite(project.load(), project.build, build_label="x", seed=0)
    assert card.harness_version == scorecard.source_hash() and card.harness_version.startswith("sha256:")


PLANTED = "PLANTED-c4e1"


def test_what_a_checker_prints_is_nowhere_in_the_scorecard(project, write_exec, capfd):
    for name, status in (("yes", 0), ("no", 1), ("broken", 3)):
        write_exec(project.holdouts / "checkers" / name,
                   f"#!/bin/sh\necho {PLANTED}-out\necho {PLANTED}-err >&2\nsleep 0.2\nexit {status}\n")
    project.manifest(checkers={name: f"checkers/{name}" for name in ("yes", "no", "broken")})
    for name in ("yes", "no", "broken"):
        project.add(name, steps=[{"run": "greet", "args": ["x"], "env": {"NAMES_CMD": "{twin:names}"},
                                  "expect": {"stdout": {"check": name}, "stderr": {"check": "yes"}}}])
    card = scorecard.run_suite(project.load(), project.build, build_label="abc", seed=7)
    assert {s.id: s.result for s in card.scenarios} == {"yes": "pass", "no": "fail", "broken": "error"}
    assert PLANTED not in card.model_dump_json()
    captured = capfd.readouterr()
    assert PLANTED not in captured.out + captured.err
    assert all(s.duration_s >= 0.2 for s in card.scenarios)   # a checker's run time is the scenario's
