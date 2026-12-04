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
    card = scorecard.run_suite(project.load(), project.build, build_label="", seed=0)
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
