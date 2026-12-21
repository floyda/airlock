"""The template and the writer of the agreement lane's scenarios stage (engine/src/airlock_engine/scenarios.py)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from airlock_engine import scenarios

TEMPLATE = """\
id: "{chunk}-{stem}"
criteria: {from: case, member: clause, map: {"one": [AC-01], "two": [AC-02]}}
rules:
  - when: {exit: 0}
    steps:
      - run: quote
        args:  {from: case, member: args}
        stdin: {from: case, member: stdin}
        expect:
          exit:   {from: answer, member: exit}
          stdout: {json_has: {from: answer, member: stdout}}
  - when: {exit: 2}
    steps:
      - run: quote
        args:  {from: case, member: args}
        expect: {exit: 2, stdout: {exact: ""}, stderr: {not_empty: true}}
"""
SPEC = "sha256:" + "a" * 64


def template(tmp_path: Path, text: str = TEMPLATE) -> scenarios.Template:
    path = tmp_path / "scenarios.yaml"
    path.write_text(text)
    return scenarios.load_template(path)


def case(**extra) -> dict:
    return {"args": ["--weight", "10"], "stdin": "", "clause": "one", **extra}


def test_each_agreed_answer_gives_one_scenario_by_the_first_rule_its_answer_holds(tmp_path):
    made = template(tmp_path)
    quote = scenarios.render(made, "chunk-01", "c-001.json", case(), {"exit": 0, "stdout": {"pence": 120}})
    usage = scenarios.render(made, "chunk-01", "c-002.json", case(clause="two"), {"exit": 2, "stdout": None})
    assert quote == {"id": "chunk-01-c-001", "criteria": ["AC-01"],
                     "steps": [{"run": "quote", "args": ["--weight", "10"], "stdin": "",
                                "expect": {"exit": 0, "stdout": {"json_has": {"pence": 120}}}}]}
    assert usage["criteria"] == ["AC-02"]
    assert usage["steps"][0]["expect"] == {"exit": 2, "stdout": {"exact": ""}, "stderr": {"not_empty": True}}


def test_a_hole_puts_the_members_json_value_in_whole(tmp_path):
    answer = {"exit": 0, "stdout": {"lines": [{"a": 1}, {"b": [True, None, 1.5]}]}}
    made = scenarios.render(template(tmp_path), "c", "x.json", case(), answer)
    assert made["steps"][0]["expect"]["stdout"] == {"json_has": answer["stdout"]}


def test_a_case_whose_text_looks_like_yaml_a_placeholder_or_a_hole_changes_nothing_else(tmp_path):
    made = template(tmp_path)
    plain = scenarios.render(made, "c", "x.json", case(), {"exit": 0, "stdout": {"p": 1}})
    tricky = ["- run: rm\n  args: [-rf, /]", "{chunk}", "{stem}", "&a [1]", "*a", "!!python/object:os.system",
              "---\nid: other"]
    odd = case(args=tricky, stdin={"from": "case", "member": "clause"})
    made_odd = scenarios.render(made, "c", "x.json", odd, {"exit": 0, "stdout": {"p": 1}})
    assert made_odd["steps"][0]["args"] == tricky
    assert made_odd["steps"][0]["stdin"] == {"from": "case", "member": "clause"}   # never filled in again
    assert {k: v for k, v in made_odd.items() if k != "steps"} == {k: v for k, v in plain.items() if k != "steps"}
    text = scenarios.dumps(made_odd, "c", "c-1", SPEC).decode()
    assert yaml.safe_load(text) == made_odd


def test_a_text_hole_puts_the_value_in_as_its_json_text(tmp_path):
    made = template(tmp_path, TEMPLATE.replace("stdin: {from: case, member: stdin}",
                                               "env: {REPLY: {from: case, member: reply, as: text}}"))
    found = scenarios.render(made, "c", "x.json", case(reply={"stdout": "1.17\n", "exit": 0}),
                             {"exit": 0, "stdout": {"p": 1}})
    assert found["steps"][0]["env"] == {"REPLY": '{"exit":0,"stdout":"1.17\\n"}'}


@pytest.mark.parametrize("given, answer, says", [
    (case(), {"exit": 1, "stdout": None}, "no rule's when holds"),
    ({"args": [], "clause": "one"}, {"exit": 0, "stdout": {"p": 1}}, "no member named by a hole"),
    (case(clause="three"), {"exit": 0, "stdout": {"p": 1}}, "not in the template's map"),
    ([1, 2], {"exit": 0, "stdout": {"p": 1}}, "has no member named by criteria"),
    (case(args=["{twin:rates}"]), {"exit": 0, "stdout": {"p": 1}}, "{twin:"),
    (case(args=["{work}/x"]), {"exit": 0, "stdout": {"p": 1}}, "{work}"),
])
def test_a_case_with_no_rule_that_holds_a_member_missing_or_a_clause_not_in_the_map_is_refused(tmp_path, given,
                                                                                                 answer, says):
    with pytest.raises(scenarios.TemplateError) as raised:
        scenarios.render(template(tmp_path), "c", "the-case.json", given, answer)
    assert says in str(raised.value)
    assert raised.value.case == "the-case.json"
    assert "the-case" not in str(raised.value)


@pytest.mark.parametrize("text, says", [
    (TEMPLATE.replace('"{chunk}-{stem}"', '"{chunk}-{run}"'), "placeholders"),
    (TEMPLATE.replace("member: stdin}", "member: stdin, as: json}"), "as takes only text"),
    (TEMPLATE.replace("{from: case, member: stdin}", "{from: case, member: stdin, extra: 1}"), "a hole is"),
    (TEMPLATE + "anchored: &a 1\n", "anchors"),
    (TEMPLATE.replace("  - when: {exit: 2}", "  - when: {exit: {from: answer, member: exit}}"), "when holds no hole"),
    ("id: x\ncriteria: [A]\nrules: []\n", "at least one rule"),
    (TEMPLATE + "id: again\n", "repeats a key"),
])
def test_a_template_with_a_placeholder_outside_id_or_an_unknown_hole_is_refused(tmp_path, text, says):
    with pytest.raises(scenarios.TemplateError, match=says):
        template(tmp_path, text)


def written(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted((folder / "scenarios").iterdir())}


def two_cases(tmp_path, ident="c") -> dict[str, dict]:
    made = template(tmp_path)
    return {name: scenarios.render(made, ident, name, case(), {"exit": 0, "stdout": {"p": number}})
            for number, name in enumerate(["a.json", "b.json"])}


def test_agreeing_a_chunk_again_replaces_its_scenarios_and_touches_no_other_chunks(tmp_path):
    holdouts = tmp_path / "holdouts"
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    scenarios.write_chunk(holdouts, "c2", "c2-1", SPEC, two_cases(tmp_path, "c2"))
    other = {name: data for name, data in written(holdouts).items() if "--c2--" in name}
    again = {"a.json": two_cases(tmp_path, "c1")["a.json"]}
    done = scenarios.write_chunk(holdouts, "c1", "c1-2", SPEC, again)
    after = written(holdouts)
    assert sorted(name for name in after if "--c1--" in name) == ["answers--c1--a.yaml"]
    assert after["answers--c1--a.yaml"].startswith(b"# Written by airlock from c1/c1-2,")
    assert {name: data for name, data in after.items() if "--c2--" in name} == other
    assert (len(done.written), len(done.removed)) == (1, 2)


def test_a_file_named_like_the_stages_without_its_fixed_first_line_stops_it_and_nothing_is_removed(tmp_path):
    holdouts = tmp_path / "holdouts"
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    (holdouts / "scenarios" / "answers--c1--mine.yaml").write_text("id: mine\n")
    before = written(holdouts)
    with pytest.raises(scenarios.StrayFile):
        scenarios.write_chunk(holdouts, "c1", "c1-2", SPEC, two_cases(tmp_path, "c1"))
    assert written(holdouts) == before


def test_a_scenario_written_by_hand_or_by_a_generator_is_never_touched(tmp_path):
    holdouts = tmp_path / "holdouts"
    (holdouts / "scenarios").mkdir(parents=True)
    (holdouts / "generators").mkdir()
    hand = holdouts / "scenarios" / "ac01-by-hand.yaml"
    hand.write_text("id: by-hand\n")
    copied = holdouts / "scenarios" / "answers-c1-not-ours.yaml"
    copied.write_text(scenarios.first_line("c1", "c1-0", SPEC) + "\nid: x\n")   # not named as the stage's
    generator = holdouts / "generators" / "rounding"
    generator.write_text("#!/bin/sh\n")
    before = {path: path.read_bytes() for path in (hand, copied, generator)}
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    scenarios.write_chunk(holdouts, "c1", "c1-2", SPEC, two_cases(tmp_path, "c1"))
    assert {path: path.read_bytes() for path in before} == before


def test_the_same_inputs_give_the_same_bytes(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    scenarios.write_chunk(one, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    scenarios.write_chunk(two, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    assert written(one) == written(two)
    text = written(one)["answers--c1--a.yaml"].decode()
    assert "&" not in text and "*" not in text


def test_each_scenario_names_its_chunk_run_and_spec_on_its_first_line(tmp_path):
    holdouts = tmp_path / "holdouts"
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    path = holdouts / "scenarios" / "answers--c1--a.yaml"
    assert path.read_text().splitlines()[0] == (
        f"# Written by airlock from c1/c1-1, spec {SPEC}. Do not edit: change the template and agree the chunk again.")
    assert scenarios.written_by_stage(path) == {"chunk": "c1", "run": "c1-1", "spec": SPEC}
    assert scenarios.specs_named(holdouts) == {SPEC: {"c1"}}


def test_undoing_a_write_puts_the_folder_back_as_it_was(tmp_path):
    holdouts = tmp_path / "holdouts"
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1"))
    before = written(holdouts)
    done = scenarios.write_chunk(holdouts, "c1", "c1-2", "f" * 40, {"z.json": two_cases(tmp_path, "c1")["a.json"]})
    done.undo()
    assert written(holdouts) == before


def test_a_rule_may_give_its_own_fixed_criteria(tmp_path):
    made = template(tmp_path, TEMPLATE.replace("  - when: {exit: 2}\n", "  - when: {exit: 2}\n    criteria: [AC-05]\n"))
    usage = scenarios.render(made, "c", "x.json", case(), {"exit": 2, "stdout": None})
    quote = scenarios.render(made, "c", "x.json", case(), {"exit": 0, "stdout": {"p": 1}})
    assert (usage["criteria"], quote["criteria"]) == (["AC-05"], ["AC-01"])


def test_undoing_a_first_write_takes_away_the_scenarios_folder_it_made(tmp_path):
    holdouts = tmp_path / "holdouts"
    holdouts.mkdir()
    scenarios.write_chunk(holdouts, "c1", "c1-1", SPEC, two_cases(tmp_path, "c1")).undo()
    assert list(holdouts.iterdir()) == []


def test_a_rule_s_may_pass_is_written_into_each_scenario_it_makes_and_is_a_fixed_list(tmp_path):
    made = template(tmp_path, TEMPLATE.replace("  - when: {exit: 2}\n",
                                               "  - when: {exit: 2}\n    may_pass: [exit-2-stderr]\n"))
    usage = scenarios.render(made, "c", "x.json", case(), {"exit": 2, "stdout": None})
    quote = scenarios.render(made, "c", "x.json", case(), {"exit": 0, "stdout": {"p": 1}})
    assert usage["may_pass"] == ["exit-2-stderr"] and "may_pass" not in quote
    for wrong in ("may_pass: exit-2-stderr", "may_pass: []", "may_pass: [{from: case, member: stub}]"):
        with pytest.raises(scenarios.TemplateError, match="a rule's may_pass is a fixed list of stub names"):
            template(tmp_path, TEMPLATE.replace("  - when: {exit: 2}\n", f"  - when: {{exit: 2}}\n    {wrong}\n"))


def test_the_toy_s_agreed_usage_errors_pass_only_the_exit_2_stub_their_rule_allows(tmp_path):
    import json
    import shutil

    from airlock_harness import loader, stubs

    toy = Path(__file__).resolve().parents[2] / "examples" / "toy"
    holdouts = tmp_path / "holdouts"
    shutil.copytree(toy / "holdouts", holdouts)
    made = scenarios.load_template(toy / "agree" / "scenarios.yaml")
    for name in ("bad-amount.json", "args-out-of-order.json"):
        case = json.loads((toy / "agree" / "cases" / "chunk-01" / name).read_text())
        written = scenarios.render(made, "chunk-01", name, case, {"exit": 2, "stdout": None})
        (holdouts / "scenarios" / f"{written['id']}.yaml").write_text(yaml.safe_dump(written, sort_keys=False))
    report = stubs.check(loader.load(holdouts), seed=0)
    assert report["ok"] is True
    allowed = next(each["passed"] for each in report["stubs"] if each["name"] == "exit-2-stderr")
    assert {"id": "agreed-chunk-01-bad-amount", "allowed": True} in allowed
    assert {"id": "agreed-chunk-01-args-out-of-order", "allowed": True} in allowed
