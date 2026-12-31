import json
from pathlib import Path

import pytest

from airlock_engine import lanes
from engine_helpers import CASELESS, LANES


def test_a_lane_file_loads_with_its_paths_resolved_beside_it(project):
    config = lanes.load(project / "lanes.yaml")
    lane = config.lanes["toy"]
    assert config.dir == project.resolve()
    assert lane.holdouts == project.resolve() / "holdouts" and lane.tickets == project.resolve() / "tickets"
    assert lane.repo.name == str(project.resolve() / "origin.git")
    assert lane.budgets.iterations == 3 and lane.budgets.ticket_usd == 2.0 and lane.credential is None
    assert lane.spec == project.resolve() / "spec" and lane.graph == "default" and len(config.graphs["default"]) == 4


def test_a_github_repo_name_and_a_home_relative_credential_are_kept_as_meant(project):
    text = LANES.replace("{forge: local, name: origin.git, base: main}", "{forge: github, name: someone/thing, base: main}")
    text = text.replace("    budgets:", "    credential: {kind: api_key, file: ~/.config/airlock/key}\n    budgets:")
    (project / "lanes.yaml").write_text(text)
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    assert lane.repo.name == "someone/thing"
    assert lane.credential.kind == "api_key" and lane.credential.file == Path.home() / ".config/airlock/key"


@pytest.mark.parametrize("old, new, says", [
    ("version: 1", "version: 2", "version"),
    ("iterations: 3", "iterations: 0", "lanes.toy.budgets.iterations"),
    ("ticket_usd: 2.00", "ticket_usd: lots", "lanes.toy.budgets.ticket_usd"),
    ("    graph:      default\n", "", "lanes.toy.graph"),
    ("    spec:       spec\n", "    spec:       spec\n    colour:     blue\n", "lanes.toy.colour"),
    ("forge: local", "forge: sourcehut", "lanes.toy.repo.forge"),
])
def test_a_bad_lane_file_is_refused_naming_the_setting(project, old, new, says):
    assert old in LANES
    (project / "lanes.yaml").write_text(LANES.replace(old, new))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any(says in problem for problem in caught.value.problems)


def test_a_file_that_is_not_yaml_or_is_missing_is_refused(project):
    (project / "lanes.yaml").write_text("lanes: [")
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "nowhere.yaml")


def test_paths_that_do_not_exist_are_problems(project):
    text = LANES.replace("holdouts:   holdouts", "holdouts:   nowhere").replace("graph:      default", "graph:      other")
    text = text.replace("    budgets:", "    credential: {kind: subscription, file: no-token}\n    budgets:")
    (project / "lanes.yaml").write_text(text)
    found = lanes.problems(lanes.load(project / "lanes.yaml"))
    assert len(found) == 3
    assert any("holdouts" in p for p in found) and any("graph other" in p for p in found) and any("no-token" in p for p in found)
    (project / "lanes.yaml").write_text(LANES)
    assert lanes.problems(lanes.load(project / "lanes.yaml")) == []


@pytest.mark.parametrize("given", ["../shared/spec", "/somewhere/spec"])
def test_the_spec_is_a_folder_on_the_host_resolved_beside_the_lane_file(project, given):
    (project / "lanes.yaml").write_text(LANES.replace("    spec:       spec\n", f"    spec:       {given}\n"))
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    assert lane.spec == project.resolve() / given      # an absolute path stays as it is


def test_a_spec_that_is_not_a_folder_is_a_problem(project):
    (project / "lanes.yaml").write_text(LANES.replace("    spec:       spec\n", "    spec:       nowhere\n"))
    assert lanes.problems(lanes.load(project / "lanes.yaml")) == [
        f"lane toy: spec is not a folder: {project.resolve() / 'nowhere'}"]


LANE_FOLDER = "lane toy: spec holds the lane file's folder; the run records and the lane file would be handed to a worker"
HIDDEN = "lane toy: spec is inside, or holds, hidden tests; a worker would be handed them"
CREDENTIAL = "lane toy: spec holds a credential file"
TICKETS = "lane toy: spec holds a tickets folder"


def spec_problems(project, spec: str, text: str = LANES) -> list[str]:
    (project / "lanes.yaml").write_text(text.replace("    spec:       spec\n", f"    spec:       {spec}\n"))
    return lanes.problems(lanes.load(project / "lanes.yaml"))


@pytest.mark.parametrize("spec", [".", ".."])
def test_a_spec_folder_that_is_or_holds_the_lane_file_s_folder_is_a_problem(project, spec):
    assert spec_problems(project, spec) == [LANE_FOLDER, HIDDEN, TICKETS]


def test_a_spec_folder_that_is_the_hidden_tests_folder_is_a_problem(project):
    assert spec_problems(project, "holdouts") == [HIDDEN]


def test_a_spec_folder_inside_the_hidden_tests_is_a_problem(project, tmp_path):
    (tmp_path / "hold" / "scenarios").mkdir(parents=True)
    (tmp_path / "hold" / "airlock.yaml").write_text((project / "holdouts" / "airlock.yaml").read_text())
    text = LANES.replace("holdouts:   holdouts", "holdouts:   ../hold")
    assert spec_problems(project, "../hold/scenarios", text) == [HIDDEN]


def test_a_spec_folder_that_holds_another_lane_s_hidden_tests_is_a_problem(project):
    (project / "spec" / "joint-tests").mkdir()
    (project / "spec" / "joint-tests" / "airlock.yaml").write_text("project: x\ncriteria: [AC-01]\n")
    text = LANES.replace("graphs:\n", "  together:\n    inputs:\n"
                         "      first: {repo: {forge: local, name: origin.git, base: main}, "
                         "build: {command: \"sh build.sh\", built_dir: out}}\n"
                         "    holdouts: spec/joint-tests\ngraphs:\n", 1)
    assert spec_problems(project, "spec", text) == [HIDDEN]


def test_a_spec_folder_that_holds_a_credential_file_is_a_problem(project):
    (project / "spec" / "token").write_text("x")
    text = LANES.replace("    budgets:", "    credential: {kind: subscription, file: spec/token}\n    budgets:")
    assert spec_problems(project, "spec", text) == [CREDENTIAL]


def test_a_spec_folder_that_holds_a_tickets_folder_is_a_problem(project):
    (project / "tickets").rename(project / "spec" / "tickets")
    text = LANES.replace("tickets:    tickets", "tickets:    spec/tickets")
    assert spec_problems(project, "spec", text) == [TICKETS]


@pytest.mark.parametrize("target, found", [("holdouts", [HIDDEN]), (".", [LANE_FOLDER, HIDDEN, TICKETS])])
def test_a_spec_folder_reached_through_a_symbolic_link_is_checked_where_it_leads(project, target, found):
    (project / "look").symlink_to(project / target)
    assert spec_problems(project, "look") == found


def hold(tmp_path, project, name: str = "hold") -> None:
    """Hidden tests beside the project, with a folder of scenarios in them."""
    (tmp_path / name / "scenarios").mkdir(parents=True)
    (tmp_path / name / "airlock.yaml").write_text((project / "holdouts" / "airlock.yaml").read_text())


@CASELESS
def test_a_spec_folder_naming_the_lane_file_s_folder_in_other_letters_is_a_problem(project):
    assert spec_problems(project, "../PROJECT") == [LANE_FOLDER, HIDDEN, TICKETS]


@CASELESS
@pytest.mark.parametrize("spec", ["../HOLD/scenarios", "../HOLD"])
def test_a_spec_folder_naming_the_hidden_tests_in_other_letters_is_a_problem(project, tmp_path, spec):
    hold(tmp_path, project)
    assert spec_problems(project, spec, LANES.replace("holdouts:   holdouts", "holdouts:   ../hold")) == [HIDDEN]


@CASELESS
def test_a_spec_folder_naming_a_joint_lane_s_hidden_tests_in_other_letters_is_a_problem(project, tmp_path):
    hold(tmp_path, project, "hold2")
    text = LANES.replace("graphs:\n", "  together:\n    inputs:\n"
                         "      first: {repo: {forge: local, name: origin.git, base: main}, "
                         "build: {command: \"sh build.sh\", built_dir: out}}\n"
                         "    holdouts: ../hold2\ngraphs:\n", 1)
    assert spec_problems(project, "../HOLD2", text) == [HIDDEN]


@CASELESS
def test_a_spec_folder_holding_a_credential_file_named_in_other_letters_is_a_problem(project, tmp_path):
    (tmp_path / "spec2").mkdir()
    (tmp_path / "spec2" / "token").write_text("x")
    text = LANES.replace("    budgets:", "    credential: {kind: subscription, file: ../spec2/token}\n    budgets:")
    assert spec_problems(project, "../SPEC2", text) == [CREDENTIAL]


@CASELESS
def test_a_spec_folder_naming_a_tickets_folder_in_other_letters_is_a_problem(project, tmp_path):
    (project / "tickets").rename(tmp_path / "tk")
    assert spec_problems(project, "../TK", LANES.replace("tickets:    tickets", "tickets:    ../tk")) == [TICKETS]


def test_a_spec_folder_reached_through_a_link_in_the_middle_of_its_path_is_checked_where_it_leads(project, tmp_path):
    hold(tmp_path, project)
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "up").symlink_to(tmp_path)
    text = LANES.replace("holdouts:   holdouts", "holdouts:   ../hold")
    assert spec_problems(project, "../x/up/hold/scenarios", text) == [HIDDEN]


def test_two_folders_of_one_name_in_different_places_are_not_taken_for_one(project, tmp_path):
    hold(tmp_path / "b", project)
    (tmp_path / "a" / "hold" / "scenarios").mkdir(parents=True)
    text = LANES.replace("holdouts:   holdouts", "holdouts:   ../b/hold")
    assert spec_problems(project, "../a/hold/scenarios", text) == []
    assert spec_problems(project, "../a/hold", text) == []
    assert not lanes.inside(tmp_path / "a" / "hold", tmp_path / "b" / "hold")
    assert not lanes.inside(tmp_path / "nowhere", tmp_path / "b") and lanes.inside(tmp_path / "b" / "hold", tmp_path)


def test_the_toy_example_s_spec_holds_nothing_a_worker_may_not_see():
    toy = Path(__file__).resolve().parents[2] / "examples" / "toy" / "lanes.yaml"
    assert [each for each in lanes.problems(lanes.load(toy)) if "spec" in each] == []


def test_the_hash_changes_with_the_lane_or_its_graph_and_not_with_layout(project):
    first = lanes.load(project / "lanes.yaml").graph_hash("toy")
    (project / "lanes.yaml").write_text(LANES.replace("max_turns: 5", "max_turns:   5"))
    assert lanes.load(project / "lanes.yaml").graph_hash("toy") == first and first.startswith("sha256:")
    (project / "lanes.yaml").write_text(LANES.replace("max_turns: 5", "max_turns: 6"))
    assert lanes.load(project / "lanes.yaml").graph_hash("toy") != first
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30", "stage_minutes: 31"))
    assert lanes.load(project / "lanes.yaml").graph_hash("toy") != first


@pytest.mark.parametrize("old, new, says", [
    ("built_dir: out", "built_dir: ../out", "lanes.toy.build.built_dir"),
    ("built_dir: out", "built_dir: /out", "lanes.toy.build.built_dir"),
    ("forge: local, name: origin.git", "forge: local, name: -oProxy", "lanes.toy.repo"),
    ("forge: local, name: origin.git", "forge: github, name: nothing", "lanes.toy.repo"),
    ("forge: local, name: origin.git", "forge: github, name: a/b/c", "lanes.toy.repo"),
])
def test_paths_inside_the_repo_and_repo_names_are_confined(project, old, new, says):
    assert old in LANES
    (project / "lanes.yaml").write_text(LANES.replace(old, new))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any(says in problem for problem in caught.value.problems), caught.value.problems


def with_repo(project, repo: str):
    (project / "lanes.yaml").write_text(LANES.replace("{forge: local, name: origin.git, base: main}", repo))
    return lanes.load(project / "lanes.yaml")


@pytest.mark.parametrize("name", ["group/project", "group/sub/deeper/project", "My.Group/my_project-2"])
def test_a_gitlab_project_is_named_by_its_full_path_and_kept_as_written(project, name):
    repo = with_repo(project, f"{{forge: gitlab, name: {name}, base: main}}").lanes["toy"].repo
    assert repo.forge == "gitlab" and repo.name == name
    assert repo.host is None and repo.gitlab_host == "gitlab.com"
    assert repo.pipelines == "gate" and repo.pipeline_rule == "gate"   # the project's own CI decides, unless told


def test_a_gitlab_repo_may_name_its_own_host_and_pipeline_rule(project):
    repo = with_repo(project, "{forge: gitlab, host: gitlab.example.com, name: g/p, base: main, pipelines: skip}"
                     ).lanes["toy"].repo
    assert repo.gitlab_host == "gitlab.example.com" and repo.pipeline_rule == "skip"


@pytest.mark.parametrize("repo, says", [
    ("{forge: github, name: o/r, base: main, host: gitlab.example.com}", "host is only for a gitlab repo"),
    ("{forge: local, name: origin.git, base: main, host: gitlab.example.com}", "host is only for a gitlab repo"),
    ("{forge: local, name: origin.git, base: main, pipelines: skip}", "pipelines is only for a gitlab or github repo"),
    ("{forge: gitlab, name: g/p, base: main, pipelines: sometimes}", "lanes.toy.repo.pipelines"),
])
def test_a_gitlab_setting_on_another_forge_or_an_unknown_pipeline_rule_is_refused(project, repo, says):
    with pytest.raises(lanes.LaneError) as caught:
        with_repo(project, repo)
    assert any(says in problem for problem in caught.value.problems), caught.value.problems


@pytest.mark.parametrize("host", ["https://gitlab.example.com", "gitlab.example.com/path", "gitlab.example.com:8443",
                                  "user@gitlab.example.com", "GitLab.example.com", "gitlab", "10.0.0.1",
                                  "-oProxyCommand=x.example.com", ""])
def test_a_gitlab_host_must_be_a_bare_lower_case_name(project, host):
    with pytest.raises(lanes.LaneError) as caught:
        with_repo(project, f"{{forge: gitlab, host: '{host}', name: g/p, base: main}}")
    assert any("lanes.toy.repo" in problem and "is not a host name" in problem
               for problem in caught.value.problems), caught.value.problems


@pytest.mark.parametrize("name", ["project", "group//project", "-group/project", ".group/project", "group/project.git",
                                  "group/project.atom", "group/Project.GIT", "group/pro ject", "group/pro%2fject",
                                  "group/pro?ject", "/group/project", "group/project/", "group/..", "group/-oProxy"])
def test_a_gitlab_project_path_that_gitlab_would_not_take_is_refused(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        with_repo(project, f"{{forge: gitlab, name: '{name}', base: main}}")
    assert any("lanes.toy.repo" in problem and "a gitlab project is named group/project" in problem
               for problem in caught.value.problems), caught.value.problems


def test_a_file_that_is_not_utf8_is_refused(project):
    (project / "lanes.yaml").write_bytes(b"version: \xff\n")
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")


def test_an_unknown_user_in_a_path_is_a_problem_not_a_crash(project):
    text = LANES.replace("    budgets:", "    credential: {kind: api_key, file: '~nosuchuser_zz/k'}\n    budgets:")
    (project / "lanes.yaml").write_text(text)
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any("lanes.toy.credential.file" in problem for problem in caught.value.problems)


def test_a_build_has_a_size_cap_with_a_default(project):
    assert lanes.load(project / "lanes.yaml").lanes["toy"].build.max_mb == 200
    (project / "lanes.yaml").write_text(LANES.replace("built_dir: out}", "built_dir: out, max_mb: 5}"))
    assert lanes.load(project / "lanes.yaml").lanes["toy"].build.max_mb == 5
    (project / "lanes.yaml").write_text(LANES.replace("built_dir: out}", "built_dir: out, max_mb: 0}"))
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")


def test_web_search_is_on_unless_the_lane_switches_it_off(project):
    assert lanes.load(project / "lanes.yaml").lanes["toy"].web_search is True
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    web_search: false\n    budgets:"))
    assert lanes.load(project / "lanes.yaml").lanes["toy"].web_search is False
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    web_search: sometimes\n    budgets:"))
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")


def test_a_lanes_hard_cap_is_the_engines_unless_it_asks_for_the_meter(project):
    budgets = lanes.load(project / "lanes.yaml").lanes["toy"].budgets
    assert (budgets.cap, budgets.hard_usd, budgets.hard()) == ("engine", None, 3.00)      # 1.5 x ticket_usd
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter, hard_usd: 2.50}"))
    budgets = lanes.load(project / "lanes.yaml").lanes["toy"].budgets
    assert (budgets.cap, budgets.hard()) == ("meter", 2.50)
    for bad in ("cap: gateway", "hard_usd: 1.00", "hard_usd: 0", "hard_usd: .inf", "hard_usd: .nan"):
        (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", f"stage_minutes: 30, {bad}}}"))
        with pytest.raises(lanes.LaneError):
            lanes.load(project / "lanes.yaml")


@pytest.mark.parametrize("bad", [".inf", ".nan"])
def test_a_ticket_budget_that_is_not_a_finite_number_is_refused(project, bad):
    (project / "lanes.yaml").write_text(LANES.replace("ticket_usd: 2.00", f"ticket_usd: {bad}"))
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")


def with_line(project, line: str):
    (project / "lanes.yaml").write_text(LANES.replace("    graph:      default\n", f"    {line}\n    graph:      default\n", 1))
    return lanes.load(project / "lanes.yaml").lanes["toy"]


def test_a_lane_without_images_packages_or_lock_has_none(project):
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    assert lane.images is None and lane.packages == () and lane.lock is None


def test_a_lane_names_its_two_image_definitions_its_package_hosts_and_its_lock_file(project):
    lane = with_line(project, "images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n"
                              "    packages:   [packages.example, files.packages.example]\n"
                              "    lock:       deps.lock")
    assert (lane.images.dev, lane.images.run) == ("images/dev.Dockerfile", "images/run.Dockerfile")
    assert lane.packages == ("packages.example", "files.packages.example") and lane.lock == "deps.lock"


@pytest.mark.parametrize("line, says", [
    ("images:     {dev: images/dev.Dockerfile}", "lanes.toy.images.run"),
    ("images:     {dev: ../dev.Dockerfile, run: run.Dockerfile}", "lanes.toy.images.dev"),
    ("images:     {dev: /etc/dev.Dockerfile, run: run.Dockerfile}", "lanes.toy.images.dev"),
    ("lock:       ../deps.lock", "lanes.toy.lock"),
    ("packages:   [\"https://packages.example\"]", "lanes.toy.packages"),
    ("packages:   [\"packages.example:443\"]", "lanes.toy.packages"),
    ("packages:   [\"packages.example/simple\"]", "lanes.toy.packages"),
    ("packages:   [\"*.example\"]", "lanes.toy.packages"),
    ("packages:   [\"packages example\"]", "lanes.toy.packages"),
    ("packages:   [\"localhost\"]", "lanes.toy.packages"),
    ("packages:   [\"10.0.0.1\"]", "lanes.toy.packages"),
    ("packages:   [PACKAGES.example, packages.example]", "lanes.toy.packages"),
    ("packages:   [\"0x7f.0x0.0x0.0x1\"]", "lanes.toy.packages"),
    ("packages:   [\"0177.0.0.0x1\"]", "lanes.toy.packages"),
    ("packages:   [\"a.example.\"]", "lanes.toy.packages"),
    ("packages:   [\"a..example\"]", "lanes.toy.packages"),
    ("packages:   [\"-a.example\"]", "lanes.toy.packages"),
    ("packages:   [\"a.example\\n\"]", "lanes.toy.packages"),
    ("packages:   [1.5]", "lanes.toy.packages"),
    ("packages:   [packages.example, packages.example]", "lanes.toy.packages"),
])
def test_a_bad_image_path_lock_path_or_package_host_is_refused_naming_the_setting(project, line, says):
    with pytest.raises(lanes.LaneError) as caught:
        with_line(project, line)
    assert any(problem.startswith(says) for problem in caught.value.problems), caught.value.problems


def test_a_host_named_twice_in_a_lane_is_refused_as_named_more_than_once(project):
    with pytest.raises(lanes.LaneError) as caught:
        with_line(project, "packages:   [packages.example, packages.example]")
    assert any("a host is named more than once" in problem for problem in caught.value.problems), caught.value.problems


@pytest.mark.parametrize("form", ["./deps", "a//b", "a/./b", "a/", "."])
@pytest.mark.parametrize("line, says", [
    ("images:     {{dev: {form}, run: run.Dockerfile}}", "lanes.toy.images.dev"),
    ("images:     {{dev: dev.Dockerfile, run: {form}}}", "lanes.toy.images.run"),
    ("lock:       {form}", "lanes.toy.lock"),
])
def test_an_image_or_lock_path_that_is_not_a_plain_file_path_is_refused_naming_the_setting(project, line, says, form):
    with pytest.raises(lanes.LaneError) as caught:
        with_line(project, line.format(form=form))
    assert any(problem.startswith(says) and "plain relative path to a file" in problem
               for problem in caught.value.problems), caught.value.problems


JOINT = """\
  together:
    inputs:
      first:  {repo: {forge: local, name: first.git, base: main}, build: {command: "sh build.sh", built_dir: out},
               images: {dev: images/dev.Dockerfile, run: images/run.Dockerfile}, packages: [packages.example]}
      second: {repo: {forge: local, name: second.git, base: main}, build: {command: "sh build.sh", built_dir: out}}
    run_on:   first
    holdouts: together
"""


def with_joint(project, text: str = JOINT):
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", text + "graphs:\n", 1))
    return lanes.load(project / "lanes.yaml")


def test_a_lane_with_inputs_is_a_joint_lane_kept_apart_from_the_ticket_lanes(project):
    config = with_joint(project)
    assert list(config.lanes) == ["toy"] and list(config.joint) == ["together"]
    lane = config.joint["together"]
    assert list(lane.inputs) == ["first", "second"] and lane.run_on == "first" and lane.test_minutes == 30
    assert lane.holdouts == project.resolve() / "together"
    assert lane.inputs["first"].repo.name == str(project.resolve() / "first.git")
    assert lane.inputs["first"].packages == ("packages.example",) and lane.inputs["second"].images is None
    assert config.joint_hash("together").startswith("sha256:") and config.joint_hash("together") != config.graph_hash("toy")


def test_a_lane_file_may_hold_only_a_joint_lane_and_no_graphs(tmp_path):
    (tmp_path / "lanes.yaml").write_text("version: 1\nlanes:\n" + JOINT)
    config = lanes.load(tmp_path / "lanes.yaml")
    assert config.lanes == {} and list(config.joint) == ["together"] and config.graphs == {}


@pytest.mark.parametrize("old, new, says", [
    ("    run_on:   first\n", "    run_on:   third\n", "lanes.together: run_on names third, which is not an input"),
    ("    run_on:   first\n", "    run_on:   second\n", "lanes.together: run_on names second, which has no images"),
    ("      second:", "      Second One:", "lanes.together: an input's name is lower-case letters, digits, - and _"),
    ("{forge: local, name: second.git, base: main}", "{forge: github, name: o/second, base: main}",
     "lanes.together: every input must be on the same kind of forge"),
    ("{forge: local, name: first.git, base: main}", "{forge: gitlab, host: one.example.com, name: g/first, base: main}",
     "lanes.together: every input must be on the same kind of forge"),
    ("    holdouts: together\n", "", "lanes.together.holdouts"),
    ("    holdouts: together\n", "    holdouts: together\n    tickets: tickets\n",
     "lanes.together: a lane with inputs is a joint lane and takes only inputs, run_on, holdouts and test_minutes; "
     "it has: tickets"),
    ("    holdouts: together\n", "    holdouts: together\n    repo: {forge: local, name: x.git, base: main}\n"
     "    graph: default\n",
     "lanes.together: a lane with inputs is a joint lane and takes only inputs, run_on, holdouts and test_minutes; "
     "it has: repo, graph"),
    ("packages: [packages.example]", "packages: [\"https://x\"]", "lanes.together.inputs.first.packages"),
])
def test_a_bad_joint_lane_is_refused_naming_the_setting(project, old, new, says):
    assert old in JOINT
    with pytest.raises(lanes.LaneError) as caught:
        with_joint(project, JOINT.replace(old, new))
    assert any(problem.startswith(says) for problem in caught.value.problems), caught.value.problems


@pytest.mark.parametrize("name", ["../../x", "x y"])
def test_a_joint_lane_s_name_must_be_one_a_run_and_its_folder_can_take(project, name):
    with pytest.raises(lanes.LaneError) as caught:
        with_joint(project, JOINT.replace("  together:", f'  "{name}":'))
    assert caught.value.problems == [f"lanes.{name}: a joint lane's name is 1 to 64 characters from A-Z a-z 0-9 . _ -"]


def test_a_ticket_lane_s_errors_are_named_as_before_when_a_joint_lane_is_beside_it(project):
    (project / "lanes.yaml").write_text(LANES.replace("iterations: 3", "iterations: 0").replace("graphs:\n", JOINT + "graphs:\n", 1))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any(problem.startswith("lanes.toy.budgets.iterations") for problem in caught.value.problems)


def test_a_joint_lane_s_gitlab_inputs_must_be_on_one_host(project):
    both = (JOINT.replace("{forge: local, name: first.git, base: main}", "{forge: gitlab, name: g/first, base: main}")
            .replace("{forge: local, name: second.git, base: main}",
                     "{forge: gitlab, host: gitlab.example.com, name: g/second, base: main}"))
    with pytest.raises(lanes.LaneError) as caught:
        with_joint(project, both)
    assert any(problem.startswith("lanes.together: every input must be on the same host")
               for problem in caught.value.problems), caught.value.problems
    same = both.replace("host: gitlab.example.com, ", "")
    assert with_joint(project, same).joint["together"].inputs["second"].repo.name == "g/second"


GATE_REPO = "{forge: gitlab, name: g/p, base: main, pipelines: gate}"


def with_gate(project, repo: str = GATE_REPO, budgets: str = "", lane: str = ""):
    text = LANES.replace("{forge: local, name: origin.git, base: main}", repo)
    text = text.replace("stage_minutes: 30}", f"stage_minutes: 30{budgets}}}")
    text = text.replace("    graph:      default\n", f"{lane}    graph:      default\n")
    (project / "lanes.yaml").write_text(text)
    return lanes.load(project / "lanes.yaml").lanes["toy"]


def test_gate_is_a_pipelines_value_for_gitlab_and_github_but_not_for_a_local_repo(project):
    assert with_gate(project).repo.pipeline_rule == "gate"
    assert with_gate(project, "{forge: github, name: o/r, base: main, pipelines: gate}").repo.pipelines == "gate"
    with pytest.raises(lanes.LaneError) as caught:
        with_gate(project, "{forge: local, name: origin.git, base: main, pipelines: gate}")
    assert any("pipelines is only for a gitlab or github repo" in p for p in caught.value.problems), \
        caught.value.problems


@pytest.mark.parametrize("rule", ["on_pass", "skip", "run"])
def test_gate_and_ignore_are_the_only_pipelines_values_for_a_github_repo(project, rule):
    # GitHub cannot skip a push's workflows, so the gate either judges the runs a push started or reads none.
    with pytest.raises(lanes.LaneError) as caught:
        with_gate(project, f"{{forge: github, name: o/r, base: main, pipelines: {rule}}}")
    assert any("on a github repo, pipelines takes gate or ignore" in p for p in caught.value.problems), \
        caught.value.problems


def test_pipeline_minutes_and_pipeline_log_are_taken_on_a_github_gate_lane(project):
    lane = with_gate(project, "{forge: github, name: o/r, base: main, pipelines: gate}",
                     ", pipeline_minutes: 40", "    pipeline_log: {lines: 300, job_kb: 8, total_kb: 32}\n")
    assert lane.pipeline_minutes == 40
    assert (lane.pipeline_caps.lines, lane.pipeline_caps.job_kb, lane.pipeline_caps.total_kb) == (300, 8, 32)


@pytest.mark.parametrize("repo", ["{forge: gitlab, name: g/p, base: main, pipelines: gate, allow_workflows: true}",
                                  "{forge: github, name: o/r, base: main, pipelines: gate, allow_workflows: true}"])
def test_a_gate_lane_may_not_allow_workflows_since_a_worker_could_then_make_any_run_green(project, repo):
    with pytest.raises(lanes.LaneError) as caught:
        with_gate(project, repo)
    assert any("allow_workflows cannot go with pipelines: gate" in p for p in caught.value.problems), \
        caught.value.problems


def test_a_gate_lane_waits_30_minutes_for_its_pipeline_unless_it_says_otherwise_and_never_past_240(project):
    assert with_gate(project).pipeline_minutes == 30
    assert with_gate(project, budgets=", pipeline_minutes: 240").pipeline_minutes == 240
    for minutes in (0, 241):
        with pytest.raises(lanes.LaneError) as caught:
            with_gate(project, budgets=f", pipeline_minutes: {minutes}")
        assert any("lanes.toy.budgets.pipeline_minutes" in p for p in caught.value.problems), caught.value.problems


def test_a_gate_lanes_log_caps_default_to_200_lines_16_kb_a_job_and_64_kb_in_all(project):
    caps = with_gate(project).pipeline_caps
    assert (caps.lines, caps.job_kb, caps.total_kb) == (200, 16, 64)
    caps = with_gate(project, lane="    pipeline_log: {lines: 2000, job_kb: 64, total_kb: 256}\n").pipeline_caps
    assert (caps.lines, caps.job_kb, caps.total_kb) == (2000, 64, 256)


@pytest.mark.parametrize("cap", ["lines: 2001", "job_kb: 65", "total_kb: 257", "lines: 0", "job_kb: 0", "total_kb: 0"])
def test_a_pipeline_log_cap_outside_its_bounds_is_refused(project, cap):
    with pytest.raises(lanes.LaneError) as caught:
        with_gate(project, lane=f"    pipeline_log: {{{cap}}}\n")
    assert any("lanes.toy.pipeline_log" in p for p in caught.value.problems), caught.value.problems


@pytest.mark.parametrize("repo", ["{forge: local, name: origin.git, base: main}",
                                  "{forge: github, name: o/r, base: main, pipelines: ignore}",
                                  "{forge: gitlab, name: g/p, base: main, pipelines: on_pass}",
                                  "{forge: gitlab, name: g/p, base: main, pipelines: run}"])
@pytest.mark.parametrize("budgets, lane, setting", [
    (", pipeline_minutes: 40", "", "pipeline_minutes"),
    ("", "    pipeline_log: {lines: 300}\n", "pipeline_log"),
])
def test_pipeline_minutes_and_pipeline_log_are_refused_on_a_lane_that_is_not_gate(project, repo, budgets, lane, setting):
    with pytest.raises(lanes.LaneError) as caught:
        with_gate(project, repo, budgets, lane)
    assert any(f"{setting} is only for a lane with pipelines: gate" in p for p in caught.value.problems), \
        caught.value.problems


def test_a_lane_with_no_pipeline_settings_keeps_its_graph_hash(project):
    # The hash a lane file in the tests' own shape had before pipelines: gate existed.
    assert lanes.load(project / "lanes.yaml").graph_hash("toy") == (
        "sha256:9a89070c423b7805cd3e6a89fb38623ed4f734208eacd4f5b57f67110c636f29")


def test_a_lane_may_set_a_review_size_in_added_lines(project):
    assert lanes.load(project / "lanes.yaml").lanes["toy"].review is None
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    review:     {max_added_lines: 1500}\n    budgets:"))
    assert lanes.load(project / "lanes.yaml").lanes["toy"].review.max_added_lines == 1500


@pytest.mark.parametrize("value", ["0", "-3", "1.5", "true", "lots", "\"12\""])
def test_a_review_size_below_1_or_not_a_whole_number_is_refused(project, value):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f"    review:     {{max_added_lines: {value}}}\n    budgets:"))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any(problem.startswith("lanes.toy.review.max_added_lines") for problem in caught.value.problems), \
        caught.value.problems


@pytest.mark.parametrize("value, says", [("{max_added_lines: 10, max_files: 3}", "lanes.toy.review.max_files"),
                                         ("{}", "lanes.toy.review.max_added_lines")])
def test_review_takes_max_added_lines_and_no_other_key(project, value, says):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f"    review:     {value}\n    budgets:"))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any(problem.startswith(says) for problem in caught.value.problems), caught.value.problems


def test_the_lane_file_refuses_review_on_a_joint_lane(project):
    with pytest.raises(lanes.LaneError) as caught:
        with_joint(project, JOINT + "    review:   {max_added_lines: 100}\n")
    assert any("joint lane" in problem and "it has: review" in problem for problem in caught.value.problems), \
        caught.value.problems


def with_footprint(project, value: str) -> lanes.Lane:
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f"    footprint:  {value}\n    budgets:"))
    return lanes.load(project / "lanes.yaml").lanes["toy"]


def footprint_refused(project, value: str) -> list[str]:
    with pytest.raises(lanes.LaneError) as caught:
        with_footprint(project, value)
    return caught.value.problems


def test_a_lane_without_footprint_loads_as_before(project):
    assert lanes.load(project / "lanes.yaml").lanes["toy"].footprint is None


@pytest.mark.parametrize("value, setting, expected", [
    ("{images: host}", "images", "host"),
    ("{base_arg: BASE_IMAGE}", "base_arg", "BASE_IMAGE"),
    ('{branch: "feature/{ticket}-{counter}"}', "branch", "feature/{ticket}-{counter}"),
    ("{body: plain}", "body", "plain"),
    ("{words: [airlock, worker]}", "words", ("airlock", "worker")),
    ("{criteria: true}", "criteria", True),
    ("{criteria: all}", "criteria", "all"),
])
def test_a_lane_may_set_each_part_of_footprint_alone(project, value, setting, expected):
    footprint = with_footprint(project, value).footprint
    assert getattr(footprint, setting) == expected
    unset = {"images": None, "base_arg": None, "branch": None, "body": None, "words": (), "criteria": False}
    assert all(getattr(footprint, other) == default for other, default in unset.items() if other != setting)


@pytest.mark.parametrize("value", ["base_image", "1BASE", "BASE-IMAGE", "", "B" * 65, "AIRLOCK BASE"])
def test_base_arg_must_be_upper_case_letters_digits_and_underscores(project, value):
    problems = footprint_refused(project, f'{{base_arg: "{value}"}}')
    assert any(problem.startswith("lanes.toy.footprint.base_arg") for problem in problems), problems


@pytest.mark.parametrize("words", [["x"], ["w" * 65], [f"word{n}" for n in range(51)], ["tab\there"],
                                   ["same", "SAME"]])
def test_a_words_list_over_50_or_a_word_under_2_or_over_64_characters_is_refused(project, words):
    listed = ", ".join(f'"{each}"' for each in words)
    problems = footprint_refused(project, f"{{words: [{listed}]}}")
    assert any(problem.startswith("lanes.toy.footprint.words") for problem in problems), problems


@pytest.mark.parametrize("template", ["feature/{ticket}", "feature/{counter}", "feature/fixed", "x/{ticket}-{other}-{run}",
                                      "x/{run"])
def test_a_branch_template_without_run_or_both_ticket_and_counter_is_refused(project, template):
    problems = footprint_refused(project, f'{{branch: "{template}"}}')
    assert any(problem.startswith("lanes.toy.footprint.branch") for problem in problems), problems


@pytest.mark.parametrize("template", ["feature/{run}", "{ticket}-{counter}", "work/{ticket}/{counter}/{run}"])
def test_a_branch_template_with_run_or_both_ticket_and_counter_is_taken(project, template):
    assert with_footprint(project, f'{{branch: "{template}"}}').footprint.branch == template


def test_a_branch_name_fills_in_the_ticket_the_counter_and_the_run():
    assert lanes.branch_name("feature/{ticket}-{counter}", "T-001", 3, "r1") == "feature/T-001-3"
    assert lanes.branch_name("work/{run}", "T-001", 3, "20261211-abc") == "work/20261211-abc"
    assert lanes.branch_name(None, "T-001", 3, "r1") == "ticket/r1"


@pytest.mark.parametrize("template, ticket", [("feature/{ticket}..{counter}", "T-001"), ("feature/{ticket}-{counter}.lock", "T-001"),
                                              ("-{ticket}-{counter}", "T-001"), ("x/{ticket}-{counter}", "a..b")])
def test_a_branch_template_that_makes_a_name_git_refuses_is_refused(template, ticket):
    assert lanes.branch_problems(template, "main", [ticket])


def test_a_branch_template_that_makes_the_base_branch_is_refused():
    assert lanes.branch_problems("{ticket}{counter}", "main1", ["main"])


def test_a_good_branch_template_has_no_problems():
    assert lanes.branch_problems("feature/{ticket}-{counter}", "main", ["T-001", "T-002"]) == []


def test_host_image_paths_are_read_beside_the_lane_file(project):
    (project / "lanes.yaml").write_text(LANES.replace(
        "    budgets:", "    images:     {dev: images/dev.Dockerfile, run: /abs/run.Dockerfile}\n"
                       "    footprint:  {images: host}\n    budgets:"))
    images = lanes.load(project / "lanes.yaml").lanes["toy"].images
    assert images.dev == str(project.resolve() / "images" / "dev.Dockerfile")
    assert images.run == "/abs/run.Dockerfile"


def test_repository_image_paths_must_still_be_inside_the_repository(project):
    (project / "lanes.yaml").write_text(LANES.replace(
        "    budgets:", "    images:     {dev: /abs/dev.Dockerfile, run: run.Dockerfile}\n    budgets:"))
    with pytest.raises(lanes.LaneError) as caught:
        lanes.load(project / "lanes.yaml")
    assert any("images" in problem for problem in caught.value.problems), caught.value.problems


def test_the_lane_file_refuses_footprint_on_a_joint_lane(project):
    with pytest.raises(lanes.LaneError) as caught:
        with_joint(project, JOINT + "    footprint: {body: plain}\n")
    assert any("joint lane" in problem and "it has: footprint" in problem for problem in caught.value.problems), \
        caught.value.problems


@pytest.mark.parametrize("folder", ["spec", "holdouts", "tickets"])
def test_check_refuses_a_host_image_inside_the_spec_hidden_tests_or_tickets_folder(project, folder):
    (project / "lanes.yaml").write_text(LANES.replace(
        "    budgets:", f"    images:     {{dev: {folder}/dev.Dockerfile, run: run.Dockerfile}}\n"
                       "    footprint:  {images: host}\n    budgets:"))
    found = lanes.problems(lanes.load(project / "lanes.yaml"))
    assert any(f"images.dev is inside the lane's {folder} folder" in each for each in found), found


# A receiver for run notifications.

def receiver(at: Path) -> Path:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.write_text("#!/bin/sh\ncat > /dev/null\n")
    at.chmod(0o755)
    return at


def notifying(project, command: str, extra: str = "") -> lanes.Config:
    (project / "lanes.yaml").write_text(f"notify: {{command: {command}{extra}}}\n" + LANES)
    return lanes.load(project / "lanes.yaml")


def test_a_lane_file_may_name_a_receiver_and_its_events_default_to_every_kind(project):
    receiver(project / "notify" / "hook")
    config = notifying(project, "[notify/hook, --quiet]")
    assert config.notify.command == ("notify/hook", "--quiet")
    assert config.notify.events == ("run_started", "attempt", "run_ended", "run_refused", "agreement_handed_back",
                                    "limit_near", "burn_rate", "follow_waiting", "follow_ended")
    assert lanes.load(project / "lanes.yaml").notify is not None and lanes.problems(config) == []
    (project / "lanes.yaml").write_text(LANES)
    assert lanes.load(project / "lanes.yaml").notify is None


@pytest.mark.parametrize("command, extra", [
    ("[]", ""), ("['']", ""), ("[notify/hook]", ", events: [run_started, stage_started]"),
    ("[notify/hook]", ", events: [attempt, attempt]"), ("notify/hook", ""), ("[notify/hook]", ", colour: blue"),
])
def test_a_receiver_with_no_program_or_an_unknown_event_is_refused_by_the_lane_file(project, command, extra):
    with pytest.raises(lanes.LaneError) as caught:
        notifying(project, command, extra)
    assert any(problem.startswith("notify") for problem in caught.value.problems)


def test_a_relative_receiver_is_found_from_the_lane_files_folder_and_a_bare_name_on_path(project, tmp_path, monkeypatch):
    hook = receiver(project / "notify" / "hook")
    assert lanes.receiver(notifying(project, "[notify/hook]")) == hook.resolve()
    assert lanes.receiver(notifying(project, f"[{hook}]")) == hook.resolve()
    elsewhere = receiver(tmp_path / "bin" / "send-it")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert lanes.receiver(notifying(project, "[send-it]")) == elsewhere.resolve()
    assert lanes.receiver(notifying(project, "[not-there]")) is None


def test_check_refuses_a_receiver_whose_program_is_not_found(project):
    found = lanes.problems(notifying(project, "[notify/missing]"))
    assert found == ["notify: the receiver's program is not found: notify/missing"]


WRITTEN = {
    "the airlock folder": (".airlock/hook", "inside .airlock, where the run records and the worker's branch are"),
    "a spec folder": ("spec/hook", "inside a lane's spec folder"),
    "hidden tests": ("holdouts/hook", "inside hidden tests"),
    "a tickets folder": ("tickets/hook", "inside a tickets folder"),
    "a credential's folder": ("secrets/hook", "inside a credential file's folder"),
}


def with_credential(project) -> None:
    (project / "secrets").mkdir(exist_ok=True)
    (project / "secrets" / "key").write_text("not a real key\n")


@pytest.mark.parametrize("where", list(WRITTEN))
def test_check_refuses_a_receiver_in_the_airlock_folder_a_spec_folder_hidden_tests_a_tickets_folder_or_a_credentials_folder(
        project, where):
    path, says = WRITTEN[where]
    receiver(project / path)
    with_credential(project)
    text = LANES.replace("    budgets:", "    credential: {kind: api_key, file: secrets/key}\n    budgets:")
    (project / "lanes.yaml").write_text(f"notify: {{command: [{path}]}}\n" + text)
    found = lanes.problems(lanes.load(project / "lanes.yaml"))
    assert found == [f"notify: the receiver {path} is {says}; a worker could have written it"]


@pytest.mark.parametrize("where", list(WRITTEN))
def test_check_refuses_a_receiver_linked_into_any_of_those_folders(project, where):
    path, says = WRITTEN[where]
    real = receiver(project / path)
    with_credential(project)
    (project / "notify").mkdir()
    (project / "notify" / "hook").symlink_to(real)
    text = LANES.replace("    budgets:", "    credential: {kind: api_key, file: secrets/key}\n    budgets:")
    (project / "lanes.yaml").write_text("notify: {command: [notify/hook]}\n" + text)
    found = lanes.problems(lanes.load(project / "lanes.yaml"))
    assert found == [f"notify: the receiver notify/hook is {says}; a worker could have written it"]


def test_a_receiver_reached_through_dot_dot_into_the_airlock_folder_is_refused(project):
    receiver(project / ".airlock" / "hook")
    (project / "notify").mkdir()
    found = lanes.problems(notifying(project, "[notify/../.airlock/hook]"))
    assert len(found) == 1 and "inside .airlock" in found[0]


def test_a_bare_name_found_on_path_inside_a_spec_folder_is_refused(project, monkeypatch):
    receiver(project / "spec" / "send-it")
    monkeypatch.setenv("PATH", str(project / "spec"))
    found = lanes.problems(notifying(project, "[send-it]"))
    assert len(found) == 1 and "inside a lane's spec folder" in found[0]


def test_check_never_runs_the_receiver(project):
    hook = project / "notify" / "hook"
    hook.parent.mkdir()
    hook.write_text(f"#!/bin/sh\ntouch {project / 'ran'}\n")
    hook.chmod(0o755)
    assert lanes.problems(notifying(project, "[notify/hook]")) == []
    assert not (project / "ran").exists()


def test_naming_a_receiver_does_not_change_a_lanes_graph_hash(project):
    before = lanes.load(project / "lanes.yaml").graph_hash("toy")
    receiver(project / "notify" / "hook")
    assert notifying(project, "[notify/hook]").graph_hash("toy") == before


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x", "a//b", "./x", "a\\\\b", "x`y", ""])
def test_a_protected_path_must_be_a_plain_relative_path_in_the_repository(project, bad):
    text = LANES.replace("    budgets:", f"    protected:  [{json.dumps(bad)}]\n    budgets:")
    (project / "lanes.yaml").write_text(text)
    with pytest.raises(lanes.LaneError):
        lanes.load(project / "lanes.yaml")


def test_a_lane_takes_protected_paths_and_patterns(project):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    protected:  [check.sh, \"tsconfig*.json\"]\n    budgets:"))
    assert lanes.load(project / "lanes.yaml").lanes["toy"].protected == ("check.sh", "tsconfig*.json")
