"""airlock's skills for the owner: shipped inside airlock, copied by `airlock skills install` into the owner's own
Claude Code skills, never into a folder a worker or reader is handed. Installing copies text and runs nothing."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from airlock_engine import checks, cli, skills
from engine_helpers import git
from test_agreement import project_with

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


def installed(home, name="fix-agreement-spec") -> Path:
    return home / ".claude" / "skills" / f"airlock-{name}" / "SKILL.md"


def test_airlock_ships_the_fix_agreement_spec_skill():
    shipped = skills.shipped()
    assert "fix-agreement-spec" in shipped
    text = shipped["fix-agreement-spec"]["SKILL.md"].decode()
    assert text.startswith("---\nname: airlock-fix-agreement-spec\ndescription: ")
    assert "airlock feedback RUN FILE" in text and "Never choose the meaning" in text


def test_the_review_spec_skill_only_reports_and_never_opens_the_cases_the_answers_or_the_hidden_tests():
    text = skills.shipped()["review-spec"]["SKILL.md"].decode()
    assert text.startswith("---\nname: airlock-review-spec\ndescription: ")
    assert "Never open the lane's cases, answers or hidden tests" in text
    assert "never change a file without the owner's yes" in text and "never choose the meaning yourself" in text
    assert "or run `airlock run` yourself" in text
    for kind in ("Missing", "Contradicting", "Left behind", "Repeated", "Not needed"):
        assert f"\n**{kind}.** " in text


def test_the_review_spec_skill_says_it_is_quick_feedback_and_never_stands_in_for_the_readers():
    text = skills.shipped()["review-spec"]["SKILL.md"].decode()
    assert "Quick feedback on the quality of a specification" in text and "found 3 of 6 missing rules each time" in text
    assert "It never stands in for the two readers" in text


def test_the_write_marks_skill_gives_the_form_airlock_reads_and_forbids_opening_the_answers(tmp_path):
    import json
    import re
    from airlock_engine import marks
    text = (skills.SHIPPED / "write-marks" / "SKILL.md").read_text()
    example, = re.findall(r"```json\n(.*?)```", text, re.S)
    (tmp_path / "marks.json").write_text(json.dumps(json.loads(example)))
    found = marks.load(tmp_path / "marks.json")
    assert len(found.edits) == 2 and not found.refused_inputs
    for words in ("Never open the tests' answers", "Never take a mark out to make the count smaller",
                  "When you are not sure, mark it", "airlock check"):
        assert words in text


def test_the_operate_skill_starts_a_paid_run_only_after_the_owner_s_yes_to_a_sum_and_one_at_a_time():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    assert text.startswith("---\nname: airlock-operate\ndescription: ")
    assert "Nothing that spends starts without the owner's yes to a sum" in text
    assert "A yes covers that job and that sum, and nothing after it" in text
    assert "If that passes the sum, ask first" in text
    started = [line for line in text.splitlines() if "airlock run --lanes" in line]
    assert started and all(" --once " in line for line in started)


def test_the_operate_skill_never_chooses_a_meaning_merges_mends_a_ticket_or_writes_the_cases():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    never = text.split("\n## Never\n")[1]
    for rule in ("choose what a rule means", "spend past the sum", "merge. The owner does",
                 "finish or mend a worker's ticket by hand", "put anything of a hidden test in a ticket",
                 "open a credential file or print a token", "change airlock itself"):
        assert f"- Never {rule}" in never
    assert "do not write the cases, and do not open them" in text and "Set `writer` in the agreement lane" in text


def test_the_operate_skill_asks_once_for_the_whole_job_and_stops_early_when_the_money_goes_wrong():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    money = text.split("\n## Money\n")[1].split("\n## ")[0]
    assert "**Ask once, for the whole job**" in money and "Only the owner raises the sum" in money
    assert "**Stop and tell the owner, though money is left,**" in money


def test_the_operate_skill_asks_its_questions_in_one_list_and_settles_only_those_the_owner_hands_over():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    asking = text.split("\n## How to ask, and how to tell\n")[1].split("\n## ")[0]
    assert "**Gather your questions and ask them together**" in asking and "one question at a time" not in text.lower()
    assert "Nothing said is not a yes" in asking and "What the owner hands over you may choose" in asking
    assert "unless the owner has handed that choice to you" in text.split("\n## Never\n")[1]


def test_the_operate_skill_starts_from_a_specification_and_tickets_the_owner_brings():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    brought = text.split("\n### When they bring a specification or tickets\n")[1].split("\n### ")[0]
    assert "Keep the originals as they are" in brought
    assert "a criterion that no ticket covers, a ticket that no criterion judges" in brought
    assert "A criterion with no such sentence is a question, not a criterion" in brought


def test_the_operate_skill_makes_what_the_owner_brings_usable_by_airlock_and_proves_it_with_check():
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    brought = text.split("**Make sure that airlock can use them.**")[1].split("\n### ")[0]
    assert "run `airlock check`, and mend what it says" in brought
    assert all(f"`{field}`" in brought for field in ("id", "title", "gate"))   # the header tickets.load asks for
    assert "no network" in brought


def test_the_operate_skill_names_only_skills_and_commands_airlock_has(capsys):
    text = skills.shipped()["operate"]["SKILL.md"].decode()
    named = set(re.findall(r"`airlock-([a-z-]+)`", text)) - {"sandbox"}
    assert named == set(skills.shipped()) - {"operate"}
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    commands = set(re.search(r"\{([a-z,]+)\}", capsys.readouterr().out)[1].split(","))
    used = set(re.findall(r"(?:`|uv run )airlock ([a-z]+)", text))
    assert used and used <= commands


@pytest.mark.parametrize("name", ["spec", "the spec"])
def test_the_review_spec_skill_s_git_commands_show_every_change_to_the_spec_folder_and_nothing_beside_it(tmp_path, name):
    """Run as the skill gives them, on a spec folder inside a larger repository, with and without a space in its path."""
    text = skills.shipped()["review-spec"]["SKILL.md"].decode()
    diff, status = text.split("```\n")[1].splitlines()
    for command in (diff, status):   # the permission rule the owner is told of matches the command's beginning
        begins = command.split("SPEC")[0] + 'SPEC" ' + command.split('SPEC" ')[1].split()[0]
        assert f"`Bash({begins}:*)`" in text and command.startswith(begins)
    spec = tmp_path / "a repository" / name
    spec.mkdir(parents=True)
    top = spec.parent
    git(top, "init", "-q")
    git(top, "config", "user.email", "owner@example.invalid")
    git(top, "config", "user.name", "owner")
    (spec / "SPEC.md").write_text("The limit is 5.\nA name is kept.\n")
    (top / "beside.md").write_text("one\n")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "agreed")
    agreed = git(top, "rev-parse", "--short=12", "HEAD")
    (spec / "SPEC.md").write_text("The limit is 6.\nA name is kept.\n")
    git(top, "commit", "-q", "-am", "an edit, committed")
    (spec / "SPEC.md").write_text("The limit is 6.\nA name is dropped.\n")
    (spec / "NEW.md").write_text("not added yet\n")
    (top / "beside.md").write_text("two\n")

    def said(command: str) -> str:
        given = command.replace("SPEC", str(spec), 1).replace("COMMIT", agreed)
        return subprocess.run(["sh", "-c", given], cwd=tmp_path, check=True, capture_output=True, text=True).stdout

    shown = said(diff)
    assert "-The limit is 5." in shown and "+The limit is 6." in shown and "+A name is dropped." in shown
    assert "NEW.md" in said(status) and "beside" not in shown + said(status)


def test_each_shipped_skill_says_when_to_use_it_in_a_header_claude_code_can_read():
    for name, files in skills.shipped().items():
        head = yaml.safe_load(files["SKILL.md"].decode().split("---\n")[1])
        assert head["name"] == f"airlock-{name}"
        assert head["description"].startswith("Use when ") and len(head["description"]) <= 1024


def test_skills_list_names_each_shipped_skill_and_whether_it_is_installed_and_current(home, capsys):
    assert cli.main(["skills", "list"]) == 0
    assert "fix-agreement-spec: not installed" in capsys.readouterr().out
    assert cli.main(["skills", "install"]) == 0
    capsys.readouterr()
    assert cli.main(["skills", "list"]) == 0
    assert f"fix-agreement-spec: installed and current in {home / '.claude' / 'skills'}" in capsys.readouterr().out


def test_skills_install_writes_every_skill_into_the_users_claude_skills_folder_when_none_is_named(home, capsys):
    assert cli.main(["skills", "install"]) == 0
    for name, files in skills.shipped().items():
        for file, data in files.items():
            assert (installed(home, name).parent / file).read_bytes() == data
    out = capsys.readouterr().out
    assert f"installed fix-agreement-spec in {installed(home).parent}" in out


def test_skills_install_writes_only_the_skill_named(home):
    assert cli.main(["skills", "install", "fix-agreement-spec"]) == 0
    assert installed(home).is_file()


def test_skills_install_refuses_a_name_airlock_does_not_ship(home, capsys):
    assert cli.main(["skills", "install", "no-such-skill"]) == 2
    assert "airlock ships no skill no-such-skill" in capsys.readouterr().err
    assert not (home / ".claude").exists()


def test_installing_again_leaves_a_current_skill_as_it_is(home, capsys):
    cli.main(["skills", "install"])
    capsys.readouterr()
    assert cli.main(["skills", "install"]) == 0
    assert "fix-agreement-spec is installed and current" in capsys.readouterr().out


def test_an_older_skill_airlock_installed_is_brought_up_to_date(home, monkeypatch, capsys):
    shipped = skills.shipped()
    older = {"fix-agreement-spec": {"SKILL.md": b"---\nname: airlock-fix-agreement-spec\n---\nolder\n"}}
    monkeypatch.setattr(skills, "shipped", lambda: older)
    cli.main(["skills", "install"])
    monkeypatch.setattr(skills, "shipped", lambda: shipped)
    assert skills.state(home / ".claude" / "skills", "fix-agreement-spec") == "older"
    assert cli.main(["skills", "install"]) == 0
    assert installed(home).read_bytes() == shipped["fix-agreement-spec"]["SKILL.md"]
    assert "updated fix-agreement-spec" in capsys.readouterr().out


def test_a_skill_changed_by_hand_is_left_as_it_is_and_named_and_force_writes_over_it(home, capsys):
    cli.main(["skills", "install"])
    installed(home).write_text("my own words\n")
    capsys.readouterr()
    assert cli.main(["skills", "install"]) == 1
    said = capsys.readouterr()
    assert "fix-agreement-spec was changed by hand and was left as it is; --force writes over it" in said.err
    assert installed(home).read_text() == "my own words\n"
    assert cli.main(["skills", "list"]) == 0
    assert "fix-agreement-spec: changed by hand" in capsys.readouterr().out
    assert cli.main(["skills", "install", "--force"]) == 0
    assert installed(home).read_bytes() == skills.shipped()["fix-agreement-spec"]["SKILL.md"]


def test_a_folder_of_that_name_not_written_by_airlock_is_left_as_it_is(home, capsys):
    installed(home).parent.mkdir(parents=True)
    installed(home).write_text("someone else's\n")
    assert cli.main(["skills", "install"]) == 1
    assert installed(home).read_text() == "someone else's\n"


def test_project_installs_into_the_folders_own_claude_skills(home, project, capsys):
    path = project_with(project)
    assert cli.main(["skills", "install", "--project", str(project), "--lanes", str(path)]) == 0
    assert (project / ".claude" / "skills" / "airlock-fix-agreement-spec" / "SKILL.md").is_file()
    assert not (home / ".claude").exists()


@pytest.mark.parametrize("where", ["spec", "cases/chunk-01", "answers", "holdouts", "tickets", ".airlock"])
def test_project_refuses_a_folder_a_lane_hands_on_or_keeps_apart(home, project, where, capsys):
    path = project_with(project)
    (project / where).mkdir(parents=True, exist_ok=True)
    assert cli.main(["skills", "install", "--project", str(project / where), "--lanes", str(path)]) == 2
    assert "is inside" in capsys.readouterr().err
    assert not list((project / where).rglob("SKILL.md"))


def test_project_refuses_a_checkout_of_a_lanes_repository(home, project, tmp_path, capsys):
    path = project_with(project)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    git(checkout, "init", "-q")
    lane = next(iter(__import__("airlock_engine.lanes", fromlist=["load"]).load(path).lanes.values()))
    git(checkout, "remote", "add", "origin", lane.repo.name)
    assert cli.main(["skills", "install", "--project", str(checkout), "--lanes", str(path)]) == 2
    assert "inside a checkout of a repository a lane runs" in capsys.readouterr().err
    assert not (checkout / ".claude").exists()


def test_project_needs_a_lane_file_to_check_against(home, tmp_path, capsys):
    assert cli.main(["skills", "install", "--project", str(tmp_path), "--lanes", str(tmp_path / "none.yaml")]) == 2
    assert not (tmp_path / ".claude").exists()


def test_every_shipped_skill_passes_check_generic():
    sys.path.insert(0, str(ROOT / "tools"))
    import check_generic
    hits = [hit for hit in check_generic.find(ROOT) if "airlock_engine/skills/" in hit]
    assert hits == []
    assert list((ROOT / "engine" / "src" / "airlock_engine" / "skills").rglob("SKILL.md"))


def test_airlock_check_notes_an_installed_skill_older_than_the_one_shipped(home, project, monkeypatch):
    path = project_with(project)
    shipped = skills.shipped()
    monkeypatch.setattr(skills, "shipped", lambda: {"fix-agreement-spec": {"SKILL.md": b"older\n"}})
    skills.install(skills.user_folder(), None)
    monkeypatch.setattr(skills, "shipped", lambda: shipped)
    assert ("skill fix-agreement-spec in ~/.claude/skills is older than the one airlock ships; "
            "airlock skills install brings it up to date") in checks.notes(path)


def test_airlock_check_says_nothing_of_skills_that_are_current_or_not_installed(home, project):
    path = project_with(project)
    assert not [note for note in checks.notes(path) if "skill" in note]
    skills.install(skills.user_folder(), None)
    assert not [note for note in checks.notes(path) if "skill" in note]


def test_installing_a_skill_runs_nothing(home, monkeypatch):
    def refuse(*given, **said):
        raise AssertionError("a program was started")
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    skills.install(skills.user_folder(), None)
    assert installed(home).is_file()
    stamp = json.loads((installed(home).parent / ".airlock-skill.json").read_text())
    assert set(stamp) == {"sha256", "airlock"}


def test_project_refuses_a_claude_folder_that_is_a_link_into_a_spec_folder(home, project, tmp_path, capsys):
    path = project_with(project)
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    (folder / ".claude").symlink_to(project / "spec")
    assert cli.main(["skills", "install", "--project", str(folder), "--lanes", str(path)]) == 2
    assert "is inside" in capsys.readouterr().err
    assert not list((project / "spec").rglob("SKILL.md"))
