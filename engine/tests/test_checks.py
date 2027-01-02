import pytest

from airlock_engine import checks
from engine_helpers import GATE, GITHUB_GATE, LANES, TICKET, git


def test_a_good_project_has_no_problems(project):
    assert checks.problems(project / "lanes.yaml") == []


def test_a_git_too_old_for_airlock_is_a_problem_before_a_run_starts(project, monkeypatch):
    from airlock_sandbox import gitcheck
    monkeypatch.setattr(gitcheck, "version", lambda: (2, 43))
    assert checks.problems(project / "lanes.yaml", starting=True) == [
        "git 2.43 is too old: airlock needs git 2.44 or newer, for --no-lazy-fetch"]


def test_every_kind_of_problem_is_reported_in_one_go(project):
    text = LANES.replace("holdouts:   holdouts", "holdouts:   nowhere")
    text = text.replace("- {stage: prepare}", "- {stage: polish}")
    text = text.replace("max_turns: 5", "max_turns: none")
    (project / "lanes.yaml").write_text(text)
    found = checks.problems(project / "lanes.yaml")
    assert any("holdouts" in p for p in found)
    assert any("graph default" in p and "unknown stage polish" in p for p in found)
    assert any("graph default" in p and "max_turns" in p for p in found)


def test_a_ticket_is_checked_against_the_hidden_tests(project):
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("T-001", "T-002").replace("AC-02", "AC-09"))
    (project / "tickets" / "T-003.md").write_text("no header\n")
    found = checks.problems(project / "lanes.yaml")
    assert found == ["T-002.md: gate names AC-09, which has no hidden tests",
                     "T-003.md: needs a header between two lines of ---"]


def test_a_file_that_does_not_load_reports_only_that(project):
    (project / "lanes.yaml").write_text(LANES.replace("version: 1", "version: 9"))
    found = checks.problems(project / "lanes.yaml")
    assert len(found) == 1 and "version" in found[0]


def test_a_misshapen_graph_is_reported_with_its_name(project):
    (project / "lanes.yaml").write_text(LANES.replace("      max: iterations\n", "      max: iterations\n      colour: blue\n"))
    found = checks.problems(project / "lanes.yaml")
    assert any(p.startswith("graph default") and "colour" in p for p in found)


def test_a_bad_manifest_is_a_problem_and_the_rest_is_still_checked(project):
    (project / "holdouts" / "airlock.yaml").write_text("project: thing\n")
    (project / "lanes.yaml").write_text(LANES.replace("- {stage: prepare}", "- {stage: polish}"))
    found = checks.problems(project / "lanes.yaml")
    assert any("airlock.yaml" in p for p in found) and any("unknown stage polish" in p for p in found)


def test_one_ticket_that_is_not_utf8_does_not_stop_the_others(project):
    (project / "tickets" / "T-002.md").write_bytes(b"\xff\xfe")
    (project / "tickets" / "T-003.md").write_text("no header\n")
    found = checks.problems(project / "lanes.yaml")
    assert len(found) == 2 and found[0].startswith("T-002.md:") and found[1].startswith("T-003.md:")


def test_two_tickets_with_one_id_are_a_problem(project):
    (project / "tickets" / "T-002.md").write_text(TICKET)
    assert checks.problems(project / "lanes.yaml") == ["T-002.md: id T-001 is also used by T-001.md"]


def test_a_model_with_no_price_is_a_problem_on_a_lane_that_can_reach_a_model(project, tmp_path):
    assert checks.problems(project / "lanes.yaml") == []          # no credential: the model's name is not checked
    secret = tmp_path / "token"
    secret.write_text("tok")
    (project / "lanes.yaml").write_text(LANES.replace(
        "    budgets:", f"    credential: {{kind: subscription, file: {secret}}}\n    budgets:"))
    assert checks.problems(project / "lanes.yaml") == [
        "lane toy: model test-model has no price; add it to airlock_engine/prices.json"]


def test_a_priced_model_and_a_stage_with_nothing_to_price_are_not_reported(project, tmp_path):
    secret = tmp_path / "token"
    secret.write_text("tok")
    with_credential = LANES.replace("    budgets:", f"    credential: {{kind: subscription, file: {secret}}}\n    budgets:")
    for text in (with_credential.replace("test-model", "claude-sonnet-5-5"),
                 with_credential.replace("test-model", "\"claude-sonnet-5-5[1m]\""),
                 with_credential.replace("model: test-model, ", ""),
                 with_credential.replace("test-model", "claude-sonnet-5-5").replace("{stage: prepare}", "{stage: prepare, model: nonesuch}")):
        (project / "lanes.yaml").write_text(text)
        # a setting a non-worker stage may not take is reported by the graph check, but not as an unpriced model
        assert not any("has no price" in problem for problem in checks.problems(project / "lanes.yaml"))


MODE = ("lane toy: the engine's own count; a second Claude Code in the sandbox is not counted, "
        "and request bodies are not checked; past ticket_usd a ticket can go over by the calls in flight when the "
        "watchdog trips, up to about $5.60 each for test-model (it has no price: the dearest row's)")
GITHUB = LANES.replace("{forge: local, name: origin.git, base: main}",
                       "{forge: github, name: o/r, base: main, pipelines: ignore%s}")
NO_GATE = f"lane toy: {checks.NO_GATE_NOTE}"


EXISTING = ("lane toy: Actions is on for o/r; workflows already on the base branch run the worker's build and test "
            "scripts in its pull request, with whatever that repo gives pull requests; airlock does not stop that")


def test_every_github_lane_with_actions_on_is_told_that_existing_workflows_run_the_workers_scripts(project):
    asked: list[str] = []

    def actions(answer):
        return lambda name: asked.append(name) or answer

    (project / "lanes.yaml").write_text(GITHUB % "")
    assert checks.notes(project / "lanes.yaml", actions=actions(True)) == [MODE, NO_GATE, EXISTING]
    assert checks.notes(project / "lanes.yaml", actions=actions(False)) == [MODE, NO_GATE]
    (_, _, unknown) = checks.notes(project / "lanes.yaml", actions=actions(None))
    assert unknown.startswith("lane toy: whether Actions is on for o/r could not be asked; if it is, workflows already")
    assert asked == ["o/r"] * 3
    (project / "lanes.yaml").write_text(LANES)                     # a local forge: nothing to ask
    assert checks.notes(project / "lanes.yaml", actions=actions(True)) == [MODE] and asked == ["o/r"] * 3


def test_a_lane_that_allows_workflows_is_noted_unless_actions_is_known_to_be_off(project):
    asked: list[str] = []

    def actions(answer):
        return lambda name: asked.append(name) or answer

    (project / "lanes.yaml").write_text(GITHUB % ", allow_workflows: true")
    assert checks.notes(project / "lanes.yaml", actions=actions(False)) == [MODE, NO_GATE]
    (_, _, existing, on) = checks.notes(project / "lanes.yaml", actions=actions(True))
    (_, _, _, unknown) = checks.notes(project / "lanes.yaml", actions=actions(None))
    assert existing == EXISTING and "lane toy" in on and "Actions is on" in on and "o/r" in on
    assert "a workflow a worker commits would run outside any sandbox" in on
    assert "could not be asked" in unknown and asked == ["o/r"] * 3


SEARCH_NOTE = ("lane toy: web search is on; a worker can put what it can read (the repo and the spec, never the hidden "
               "tests or the credential) into search queries; set web_search: false to stop it")


def test_a_lane_that_can_reach_a_model_with_search_on_is_noted_as_an_accepted_risk(project, tmp_path):
    secret = tmp_path / "token"
    secret.write_text("tok")
    secret.chmod(0o600)   # as a credential file should be; one others may read has a note of its own
    held = LANES.replace("    budgets:", f"    credential: {{kind: subscription, file: {secret}}}\n    budgets:")
    (project / "lanes.yaml").write_text(held)
    assert checks.notes(project / "lanes.yaml") == [MODE, SEARCH_NOTE]
    (project / "lanes.yaml").write_text(held.replace("    budgets:", "    web_search: false\n    budgets:"))
    assert checks.notes(project / "lanes.yaml") == [MODE]
    (project / "lanes.yaml").write_text(LANES)                     # no credential: no route to a model, no note
    assert checks.notes(project / "lanes.yaml") == [MODE]


def test_notes_on_a_file_that_does_not_load_are_empty(project):
    (project / "lanes.yaml").write_text("version: 9\n")
    assert checks.notes(project / "lanes.yaml") == []


def test_a_stale_image_is_a_problem_and_not_a_note(project, monkeypatch):
    from airlock_sandbox import image
    stale = "the sandbox image airlock-base:dev holds an older harness than this checkout; run `airlock-sandbox build-image`"
    monkeypatch.setattr(image, "stale", lambda name=None: stale)
    assert checks.problems(project / "lanes.yaml") == [stale]
    assert checks.notes(project / "lanes.yaml") == [MODE]
    monkeypatch.setattr(image, "stale", lambda name=None: None)
    assert checks.problems(project / "lanes.yaml") == []


def test_check_says_each_lanes_cap_mode_in_words_and_a_metered_lane_with_no_meter_is_a_problem(project):
    from engine_helpers import FakeMeter
    (mode,) = checks.notes(project / "lanes.yaml")
    assert mode == MODE
    (project / "lanes.yaml").write_text(LANES.replace("stage_minutes: 30}", "stage_minutes: 30, cap: meter}"))
    assert checks.notes(project / "lanes.yaml") == ["lane toy: hard cap at the gateway, $3.00 a ticket"]
    meter = FakeMeter()
    assert checks.problems(project / "lanes.yaml", meter=meter) == []
    meter.down = True
    assert checks.problems(project / "lanes.yaml", meter=meter) == [
        "lane toy: cap is meter and the meter is not answering; start it with `airlock meter serve`, or see docs/meter.md"]


def test_the_engine_count_note_gives_the_overshoot_for_the_lanes_own_model(project):
    (project / "lanes.yaml").write_text(LANES.replace("model: test-model", "model: claude-sonnet-5-5"))
    (mode,) = checks.notes(project / "lanes.yaml")
    assert mode.endswith("up to about $1.12 each for claude-sonnet-5-5")


def test_a_lane_whose_image_is_not_built_for_the_base_branch_is_a_problem(project, monkeypatch):
    from airlock_engine import lane_images
    text = LANES.replace("    graph:      default\n",
                         "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n    graph:      default\n", 1)
    (project / "lanes.yaml").write_text(text)
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: "airlock-layer:feedfeedfeedfeedfeed")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: f"the image {name} is not built")
    good = "ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n"
    found = checks.problems(project / "lanes.yaml", files=lambda repo, path: good)
    assert found == [f"lane toy: images.{role}: the image airlock-layer:feedfeedfeedfeedfeed is not built for the "
                     f"base branch's images/{role}.Dockerfile; run `airlock images --lane NAME`" for role in ("dev", "run")]
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    assert checks.problems(project / "lanes.yaml", files=lambda repo, path: good) == []


def test_the_default_reader_asks_the_lane_s_own_forge_for_the_base_branch_s_file(project, monkeypatch):
    from airlock_engine import lane_images
    seed = project.parent / "seed"
    (seed / "images").mkdir()
    for role in ("dev", "run"):
        (seed / "images" / f"{role}.Dockerfile").write_text("ARG AIRLOCK_BASE\nFROM ${AIRLOCK_BASE}\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "images")
    git(seed, "push", "-q", str(project / "origin.git"), "main")
    text = LANES.replace("    graph:      default\n",
                         "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n    graph:      default\n", 1)
    (project / "lanes.yaml").write_text(text)
    monkeypatch.setattr(lane_images.layers, "tag", lambda text, base=None: "airlock-layer:0")
    monkeypatch.setattr(lane_images.layers, "missing", lambda name: None)
    assert checks.problems(project / "lanes.yaml") == []


def test_package_hosts_with_no_lock_file_named_is_a_note_not_a_problem(project):
    (project / "lanes.yaml").write_text(LANES.replace("    graph:      default\n",
                                                      "    packages:   [packages.example]\n    graph:      default\n", 1))
    assert checks.problems(project / "lanes.yaml") == []
    assert any("names no lock file" in each for each in checks.notes(project / "lanes.yaml"))


def test_an_entry_point_a_worker_cannot_be_told_is_a_problem_in_fixed_words(project):
    manifest = project / "holdouts" / "airlock.yaml"
    assert checks.problems(project / "lanes.yaml") == []
    manifest.write_text("project: thing\ncriteria: [AC-01, AC-02, AC-03]\nentry_points:\n  x: \"bin/`id`\"\n")
    assert checks.problems(project / "lanes.yaml") == [
        "lane toy: an entry point in the hidden tests' manifest is not a plain name and path; a worker cannot be told it"]


@pytest.mark.parametrize("stage", ["gather", "assemble", "verdict"])
def test_a_joint_lane_s_stage_in_a_lane_s_graph_is_a_problem(project, stage):
    (project / "lanes.yaml").write_text(LANES.replace("- {stage: prepare}", f"- {{stage: {stage}}}"))
    found = checks.problems(project / "lanes.yaml")
    assert f"graph default: stage {stage} belongs to a joint lane and cannot be used in a lane's graph" in found


def test_a_lane_that_names_the_model_s_own_host_as_a_package_host_is_a_problem(project):
    import json
    from airlock_sandbox import paths
    (host,) = [each["host"] for each in json.loads(paths.PROFILE.read_text())["endpoints"]]
    (project / "lanes.yaml").write_text(LANES.replace("    graph:      default\n",
                                                      f"    packages:   [packages.example, {host}]\n"
                                                      "    graph:      default\n", 1))
    assert checks.problems(project / "lanes.yaml") == [
        f"lane toy: packages names the model's own host, {host}; the credential's provider already opens it, "
        "and a second rule for it is refused by the gateway"]


def test_a_joint_input_that_names_the_model_s_own_host_as_a_package_host_is_a_problem(project):
    import json
    from airlock_sandbox import paths
    (host,) = [each["host"] for each in json.loads(paths.PROFILE.read_text())["endpoints"]]
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", (
        "  together:\n    inputs:\n"
        "      first: {repo: {forge: local, name: origin.git, base: main}, build: {command: \"sh build.sh\", "
        f"built_dir: out}}, packages: [{host}]}}\n"
        "    holdouts: holdouts\ngraphs:\n"), 1))
    assert (f"lane together: input first: packages names the model's own host, {host}; the credential's provider "
            "already opens it, and a second rule for it is refused by the gateway") in checks.problems(project / "lanes.yaml")


INSIDE = ("lane toy: this lane file is inside a checkout of the repository the lane runs; a worker's commit could "
          "change it: keep the lane file, the tickets and the spec outside that repository")


def checkout(folder, *remotes: str) -> None:
    git(folder, "init", "-q", "-b", "main")
    for number, url in enumerate(remotes):
        git(folder, "remote", "add", f"r{number}", url)


def inside_notes(path) -> list[str]:
    return [note for note in checks.notes(path, actions=lambda name: False) if "inside a checkout" in note]


@pytest.mark.parametrize("url", ["https://github.com/o/r.git", "https://github.com/o/r", "git@github.com:o/r.git",
                                 "ssh://git@github.com/o/r.git", "https://someone@github.com/O/R.git"])
def test_a_lane_file_inside_a_checkout_of_its_own_github_repository_is_noted(project, url):
    (project / "lanes.yaml").write_text(GITHUB % "")
    checkout(project, "https://github.com/o/elsewhere.git", url)
    assert inside_notes(project / "lanes.yaml") == [INSIDE]


def test_a_lane_file_in_a_subfolder_of_a_checkout_of_its_own_local_repository_is_noted(project, tmp_path):
    (project / "host").mkdir()
    (project / "host" / "lanes.yaml").write_text(LANES.replace("name: origin.git", f"name: {project / 'origin.git'}"))
    checkout(project, str(project / "x" / ".." / "origin.git"))
    assert inside_notes(project / "host" / "lanes.yaml") == [INSIDE]


@pytest.mark.parametrize("remotes", [("https://github.com/o/other.git", "git@github.com:someone/o/r.git",
                                      "https://example.invalid/o/r.git"), ()])
def test_a_lane_file_in_a_checkout_of_another_repository_or_of_none_is_not_noted(project, remotes):
    (project / "lanes.yaml").write_text(GITHUB % "")
    checkout(project, *remotes)
    assert inside_notes(project / "lanes.yaml") == []


def test_a_lane_file_in_a_folder_that_is_not_a_checkout_is_not_noted(project):
    (project / "lanes.yaml").write_text(GITHUB % "")
    assert inside_notes(project / "lanes.yaml") == []


def test_a_joint_lane_file_inside_a_checkout_of_one_of_its_inputs_is_noted_for_that_input(project):
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", (
        "  together:\n    inputs:\n"
        "      first:  {repo: {forge: github, name: o/first, base: main}, build: {command: \"sh build.sh\", built_dir: out}}\n"
        "      second: {repo: {forge: github, name: o/second, base: main}, build: {command: \"sh build.sh\", built_dir: out}}\n"
        "    holdouts: holdouts\ngraphs:\n"), 1))
    checkout(project, "git@github.com:o/second.git")
    assert inside_notes(project / "lanes.yaml") == [
        "lane together: input second: this lane file is inside a checkout of the repository the lane runs; a "
        "worker's commit could change it: keep the lane file, the tickets and the spec outside that repository"]


CHOICE = """    - choice: build
      converged: [{stage: deliver}]
      exhausted: [{fail: attempts_exhausted}]
"""


@pytest.mark.parametrize("choice, says", [
    ("    - choice: build\n      converged: [{stage: hand_back}]\n      exhausted: [{fail: attempts_exhausted}]\n",
     "graph default: stage hand_back is only for a choice's exhausted or stuck branch"),
    ("    - choice: build\n      converged: [{stage: deliver}]\n      exhausted: [{stage: deliver}, {fail: x}]\n",
     "graph default: stage deliver is only for a choice's converged branch"),
    ("    - choice: build\n      converged: [{stage: deliver}]\n      exhausted: [{fail: x}]\n"
     "      stuck: [{stage: deliver}]\n", "graph default: stage deliver is only for a choice's converged branch"),
    (CHOICE + "    - {stage: hand_back}\n", "graph default: stage hand_back is only for a choice's exhausted or stuck branch"),
])
def test_hand_back_and_deliver_each_belong_to_their_own_branches(project, choice, says):
    (project / "lanes.yaml").write_text(LANES.replace(CHOICE, choice))
    assert says in checks.problems(project / "lanes.yaml")


def test_a_choice_that_hands_back_on_exhausted_and_stuck_has_no_problems(project):
    choice = ("    - choice: build\n      converged: [{stage: deliver}]\n"
              "      exhausted: [{stage: hand_back}, {fail: attempts_exhausted}]\n"
              "      stuck:     [{stage: hand_back}, {fail: worker_stuck}]\n")
    (project / "lanes.yaml").write_text(LANES.replace(CHOICE, choice))
    assert checks.problems(project / "lanes.yaml") == []


GITLAB = LANES.replace("{forge: local, name: origin.git, base: main}",
                       "{forge: gitlab, host: gitlab.example.com, name: g/sub/p, base: main%s}")


class Lab:
    """A stand-in GitLab forge for `check`: its pipeline settings and its login, and what it was asked."""

    def __init__(self, enabled=True, config_path=".gitlab-ci.yml", login="ok"):
        self.settings = {"enabled": enabled, "config_path": config_path}
        self.login = login
        self.asked: list = []

    def __call__(self, repo):
        self.asked.append((repo.gitlab_host, repo.name))
        return self

    def ci_settings(self, name):
        return self.settings

    def login_state(self):
        return self.login


def gitlab_notes(project, extra="", **lab) -> list[str]:
    (project / "lanes.yaml").write_text(GITLAB % extra)
    found = checks.notes(project / "lanes.yaml", forges=Lab(**lab))
    assert found[0] == MODE
    return [each for each in found[1:] if each != NO_GATE]   # a lane not under gate has that note first


def test_a_gitlab_lane_is_told_whether_pipelines_are_on_and_where_their_configuration_lives(project):
    on = gitlab_notes(project, config_path="ci/pipeline.yml")[0]
    assert on == "lane toy: pipelines are on for g/sub/p on gitlab.example.com; their configuration is ci/pipeline.yml"
    assert gitlab_notes(project, enabled=False) == ["lane toy: pipelines are off for g/sub/p on gitlab.example.com"]
    unknown = gitlab_notes(project, enabled=None)[0]
    assert unknown == "lane toy: whether pipelines are on for g/sub/p on gitlab.example.com could not be asked"


def test_a_gitlab_lane_whose_configuration_path_could_not_be_asked_is_told_so_and_not_given_a_default(project):
    on = gitlab_notes(project, config_path=None)[0]
    assert on == ("lane toy: pipelines are on for g/sub/p on gitlab.example.com; where their configuration lives "
                  "could not be asked")


@pytest.mark.parametrize("rule", ["on_pass", "skip", "run"])
def test_a_gitlab_lane_is_told_what_its_pipeline_rule_lets_run(project, rule):
    extra = f", pipelines: {rule}"
    assert gitlab_notes(project, extra)[1:] == [f"lane toy: {checks.PIPELINE_NOTES[rule]}",
                                                f"lane toy: {checks.PIPELINE_LIMITS}"]


def test_the_pipeline_notes_say_truthfully_what_runs(project):
    on_pass, skip, run = (checks.PIPELINE_NOTES[each] for each in ("on_pass", "skip", "run"))
    assert on_pass == ("pipelines: on_pass; pushes start no pipeline; opening a merge request starts the project's "
                       "own merge-request pipeline if it has one, a handed-back draft's too, and that pipeline runs "
                       "the worker's scripts; on a pass airlock makes sure one pipeline has run for the final commit, or says "
                       "in the pull request why not")
    assert "airlock starts none" in skip and "makes sure" not in skip
    assert "starts no pipeline" in skip and "opening the merge request starts whatever" in skip
    assert "handed-back draft" in skip and "airlock does not stop that" in skip
    assert "at every push" in run and "unprotected branches" in run and "airlock does not stop that" in run
    assert checks.PIPELINE_LIMITS == ("a pipeline a person starts runs the worker's build and test scripts too; airlock "
                                      "guards the CI configuration files, not the scripts they call, and does not "
                                      "check a configuration brought in from another project or an address")


def test_a_configuration_outside_the_repository_is_noted_even_when_whether_pipelines_are_on_is_not_known(project):
    said = gitlab_notes(project, enabled=None, config_path="ci.yml@group/other")
    assert ("lane toy: the pipeline configuration for g/sub/p is ci.yml@group/other, outside the repository; airlock "
            "does not guard it") in said


def test_a_gitlab_lane_that_allows_workflows_is_told_a_committed_configuration_runs_outside_any_sandbox(project):
    said = gitlab_notes(project, ", pipelines: on_pass, allow_workflows: true")
    assert said[-1] == ("lane toy: workflows are allowed for g/sub/p; a CI configuration a worker commits would run "
                        "outside any sandbox")
    assert gitlab_notes(project, ", pipelines: on_pass, allow_workflows: true", enabled=False) == [
        "lane toy: pipelines are off for g/sub/p on gitlab.example.com"]


@pytest.mark.parametrize("elsewhere", ["ci.yml@group/other", "https://ci.example.com/pipeline.yml"])
def test_a_gitlab_configuration_in_another_project_or_at_an_address_is_said_to_be_unguarded(project, elsewhere):
    said = gitlab_notes(project, config_path=elsewhere)
    assert (f"lane toy: the pipeline configuration for g/sub/p is {elsewhere}, outside the repository; airlock does "
            "not guard it") in said


def test_a_github_lane_s_notes_never_ask_a_gitlab_forge(project):
    lab = Lab()
    (project / "lanes.yaml").write_text(GITHUB % "")
    assert checks.notes(project / "lanes.yaml", actions=lambda name: True, forges=lab) == [MODE, NO_GATE, EXISTING]
    assert lab.asked == []


@pytest.mark.parametrize("login, says", [
    ("missing", "lane toy: glab is not installed; install it, then run `glab auth login --hostname gitlab.example.com`"),
    ("rejected", "lane toy: glab is not logged in to gitlab.example.com; run `glab auth login --hostname "
                 "gitlab.example.com`"),
])
def test_a_gitlab_lane_without_glab_or_its_login_is_a_problem_naming_the_command_to_run(project, login, says):
    (project / "lanes.yaml").write_text(GITLAB % "")
    lab = Lab(login=login)
    assert says in checks.problems(project / "lanes.yaml", forges=lab)
    assert lab.asked == [("gitlab.example.com", "g/sub/p")]


def test_a_gitlab_lane_with_glab_logged_in_has_no_login_problem_and_others_are_not_asked(project):
    (project / "lanes.yaml").write_text(GITLAB % "")
    assert not any("glab" in problem for problem in checks.problems(project / "lanes.yaml", forges=Lab()))
    lab = Lab(login="rejected")
    (project / "lanes.yaml").write_text(LANES)
    assert checks.problems(project / "lanes.yaml", forges=lab) == [] and lab.asked == []


def test_a_joint_lane_s_gitlab_inputs_are_asked_about_their_login(project):
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", (
        "  together:\n    inputs:\n"
        "      first:  {repo: {forge: gitlab, name: g/first, base: main}, build: {command: \"sh build.sh\", built_dir: out}}\n"
        "    holdouts: holdouts\ngraphs:\n"), 1))
    found = checks.problems(project / "lanes.yaml", forges=Lab(login="rejected"))
    assert ("lane together: input first: glab is not logged in to gitlab.com; run `glab auth login --hostname "
            "gitlab.com`") in found


@pytest.mark.parametrize("url", ["https://gitlab.example.com/g/sub/p.git", "https://gitlab.example.com/g/sub/p",
                                 "https://someone@gitlab.example.com/G/Sub/P.git", "git@gitlab.example.com:g/sub/p.git",
                                 "ssh://git@gitlab.example.com/g/sub/p.git", "ssh://git@gitlab.example.com:2222/g/sub/p",
                                 "https://gitlab.example.com/g/sub/p/"])
def test_a_lane_file_inside_a_checkout_of_its_own_gitlab_project_is_noted(project, url):
    (project / "lanes.yaml").write_text(GITLAB % "")
    checkout(project, "https://gitlab.example.com/g/other.git", url)
    assert [note for note in checks.notes(project / "lanes.yaml", forges=Lab()) if "inside a checkout" in note] == [INSIDE]


@pytest.mark.parametrize("url", ["https://gitlab.com/g/sub/p.git", "https://gitlab.example.com/g/p.git",
                                 "git@gitlab.example.com:g/sub/p/q.git", "https://gitlab.example.com.evil.example/g/sub/p",
                                 "https://github.com/g/sub/p.git", "https://gitlab.example.com/x/g/sub/p.git"])
def test_a_lane_file_in_a_checkout_of_another_gitlab_project_or_host_is_not_noted(project, url):
    (project / "lanes.yaml").write_text(GITLAB % "")
    checkout(project, url)
    assert [note for note in checks.notes(project / "lanes.yaml", forges=Lab()) if "inside a checkout" in note] == []


def test_a_login_that_does_not_answer_in_time_is_not_a_problem(project):
    (project / "lanes.yaml").write_text(GITLAB % "")
    assert not any("glab" in problem for problem in checks.problems(project / "lanes.yaml", forges=Lab(login="unknown")))


def test_the_login_is_asked_once_a_host_with_a_short_limit(project, monkeypatch):
    from airlock_engine import forge
    made: list = []

    def for_repo(repo, sleep=None, *, timeout=None):
        made.append((repo.gitlab_host, timeout))
        return Lab()

    monkeypatch.setattr(forge, "for_repo", for_repo)
    (project / "lanes.yaml").write_text(LANES.replace("graphs:\n", (
        "  together:\n    inputs:\n"
        "      first:  {repo: {forge: gitlab, name: g/first, base: main}, build: {command: \"sh build.sh\", built_dir: out}}\n"
        "      second: {repo: {forge: gitlab, name: g/second, base: main}, build: {command: \"sh build.sh\", built_dir: out}}\n"
        "    holdouts: holdouts\ngraphs:\n"), 1))
    checks.problems(project / "lanes.yaml", files=lambda repo, path: None)
    assert made == [("gitlab.com", checks.LOGIN_LIMIT)] and checks.LOGIN_LIMIT == 20


@pytest.mark.parametrize("url", ["http://gitlab.example.com/g/sub/p.git", "gitlab.example.com:g/sub/p.git"])
def test_a_lane_file_in_a_checkout_of_its_own_gitlab_project_over_http_or_scp_without_a_user_is_noted(project, url):
    (project / "lanes.yaml").write_text(GITLAB % "")
    checkout(project, url)
    assert [note for note in checks.notes(project / "lanes.yaml", forges=Lab()) if "inside a checkout" in note] == [INSIDE]


def test_a_host_s_dots_are_matched_as_dots(project):
    (project / "lanes.yaml").write_text(GITLAB % "")
    checkout(project, "https://gitlabxexample.com/g/sub/p.git")
    assert [note for note in checks.notes(project / "lanes.yaml", forges=Lab()) if "inside a checkout" in note] == []


@pytest.mark.parametrize("gate", [GATE, GITHUB_GATE], ids=["gitlab", "github"])
def test_a_gate_lane_whose_build_loop_ends_on_its_pipeline_passing_has_no_problems(project, gate):
    (project / "lanes.yaml").write_text(gate)
    assert checks.problems(project / "lanes.yaml", forges=Lab()) == []


@pytest.mark.parametrize("graph", [
    # no pipeline stage at all
    lambda text: text.replace("        - {stage: pipeline}\n", "").replace("until: {pipeline: passed}",
                                                                        "until: {filter: passed}"),
    # a pipeline stage, but the loop still ends on filter
    lambda text: text.replace("        - {stage: pipeline}\n", "        - {stage: pipeline, stop_on: [failed]}\n").replace(
        "until: {pipeline: passed}", "until: {filter: passed}"),
])
@pytest.mark.parametrize("gate", [GATE, GITHUB_GATE], ids=["gitlab", "github"])
def test_check_refuses_a_gate_lane_whose_build_loop_does_not_end_on_its_pipeline_passing(project, graph, gate):
    (project / "lanes.yaml").write_text(graph(gate))
    assert ("lane toy: pipelines: gate needs its graph's build loop to end on the pipeline stage: "
            "until: {pipeline: passed}") in checks.problems(project / "lanes.yaml", forges=Lab())


@pytest.mark.parametrize("graph", [
    # the pipeline before the filter: it would stand in for the hidden tests
    lambda text: text.replace("        - {stage: filter,   repeat_on: [not_passed], stop_on: [untestable]}\n"
                              "        - {stage: pipeline}\n",
                              "        - {stage: pipeline}\n"
                              "        - {stage: filter,   repeat_on: [not_passed], stop_on: [untestable]}\n"),
    # no filter at all
    lambda text: text.replace("        - {stage: filter,   repeat_on: [not_passed], stop_on: [untestable]}\n", ""),
    # filter's not_passed not sent round again
    lambda text: text.replace("{stage: filter,   repeat_on: [not_passed], stop_on: [untestable]}",
                              "{stage: filter,   stop_on: [untestable, not_passed]}"),
])
@pytest.mark.parametrize("gate", [GATE, GITHUB_GATE], ids=["gitlab", "github"])
def test_check_refuses_a_gate_loop_that_does_not_end_with_a_passing_filter_then_the_pipeline(project, graph, gate):
    (project / "lanes.yaml").write_text(graph(gate))
    assert ("lane toy: pipelines: gate needs its build loop to end with filter, its not_passed in repeat_on, then "
            "pipeline") in checks.problems(project / "lanes.yaml", forges=Lab())


@pytest.mark.parametrize("rule", [", pipelines: on_pass", ", pipelines: skip", ", pipelines: run"])
def test_check_refuses_a_pipeline_stage_on_a_lane_that_is_not_gate(project, rule):
    (project / "lanes.yaml").write_text(GATE.replace(", pipelines: gate", rule))
    assert ("lane toy: its graph has a pipeline stage, which is only for a lane with pipelines: gate"
            in checks.problems(project / "lanes.yaml", forges=Lab()))


def test_check_refuses_a_pipeline_stage_outside_a_loop(project):
    (project / "lanes.yaml").write_text(GATE.replace("    - {stage: prepare}\n",
                                                     "    - {stage: prepare}\n    - {stage: pipeline}\n"))
    assert "graph default: stage pipeline is only for a build loop" in checks.problems(project / "lanes.yaml",
                                                                                      forges=Lab())


def test_check_notes_that_a_gate_lane_runs_the_workers_scripts_on_the_projects_runners(project):
    (project / "lanes.yaml").write_text(GATE)
    found = checks.notes(project / "lanes.yaml", forges=Lab())
    assert f"lane toy: {checks.PIPELINE_NOTES['gate']}" in found
    gate = checks.PIPELINE_NOTES["gate"]
    assert "at every attempt that meets every criterion" in gate and "project's runners" in gate
    assert "unprotected branches" in gate and "pushes carry ci.skip" in gate


def test_a_github_pipeline_stage_on_a_lane_that_is_not_gate_is_refused(project):
    (project / "lanes.yaml").write_text(GITHUB_GATE.replace(", pipelines: gate", ", pipelines: ignore"))
    assert ("lane toy: its graph has a pipeline stage, which is only for a lane with pipelines: gate"
            in checks.problems(project / "lanes.yaml", forges=Lab()))


def test_check_notes_what_a_github_gate_lane_runs_and_judges(project):
    (project / "lanes.yaml").write_text(GITHUB_GATE)
    found = checks.notes(project / "lanes.yaml", actions=lambda name: True)
    assert f"lane toy: {checks.GITHUB_GATE_NOTE}" in found
    assert f"lane toy: {checks.PIPELINE_NOTES['gate']}" not in found   # GitLab's words are not GitHub's
    note = checks.GITHUB_GATE_NOTE
    assert "push workflows" in note and "at every push" in note and "starting none" in note
    assert "failed steps" in note and "log tails" in note
    assert "only on pull requests" in note and "skips CI" in note


def test_a_github_gate_lane_with_actions_off_is_told_every_attempt_that_meets_the_criteria_will_stop(project):
    (project / "lanes.yaml").write_text(GITHUB_GATE)
    found = checks.notes(project / "lanes.yaml", actions=lambda name: False)
    assert ("lane toy: Actions is off for o/r, so pipelines: gate finds no workflow runs and stops every run whose "
            "attempt meets the criteria") in found
    assert f"lane toy: {checks.GITHUB_GATE_NOTE}" in found


def test_the_lane_file_init_writes_has_a_gate_graph_that_ends_on_the_pipeline_passing():
    from airlock_engine import graph as graphs
    from airlock_engine.cli import TEMPLATES
    from airlock_engine.specs import SPECS
    import yaml
    written = yaml.safe_load((TEMPLATES / "lanes.yaml").read_text().replace("@LANE@", "toy").replace("@FILE@", "x"))
    parsed = graphs.parse(written["graphs"]["gate"])
    assert graphs.check(parsed, SPECS, checks.BUDGETS) == []
    (build,) = [node for node in parsed if isinstance(node, graphs.Loop)]
    assert build.until == ("pipeline", "passed") and build.body[-1].stage == "pipeline"


def with_branch_template(project, template: str) -> None:
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f'    footprint:  {{branch: "{template}"}}\n    budgets:'))


def test_check_tries_the_template_with_the_lanes_ticket_ids(project):
    with_branch_template(project, "feature/{ticket}-{counter}")
    assert checks.problems(project / "lanes.yaml") == []
    (project / "tickets" / "T-002.md").write_text(TICKET.replace("id: T-001", "id: T..2"))
    with_branch_template(project, "feature/{ticket}-{counter}")
    found = checks.problems(project / "lanes.yaml")
    assert any("lane toy: the branch template makes" in each and "T..2" in each for each in found), found


def plain(project, extra: str = "") -> None:
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", f"    footprint:  {{body: plain{extra}}}\n    budgets:"))


def test_a_ticket_naming_a_criterion_on_a_plain_body_lane_gets_a_note(project):
    plain(project)
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Meet AC-01. Write the thing described"))
    found = [each for each in checks.notes(project / "lanes.yaml") if "plain pull request body" in each]
    assert found == ["lane toy: ticket T-001.md holds \"AC-01\", and a plain pull request body starts with the "
                     "ticket's title and body as written; reword the ticket, for example by naming what to build "
                     "rather than the criteria"]


def test_on_a_plain_body_lane_that_refuses_ids_check_refuses_a_ticket_whose_body_holds_a_criterion_id(project):
    plain(project, ", criteria: true")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Leave AC-03 for later. Write the thing described"))
    found = [each for each in checks.problems(project / "lanes.yaml") if "plain pull request body" in each]
    assert found == ["lane toy: ticket T-001.md holds \"AC-03\", and a plain pull request body starts with the "
                     "ticket's title and body as written; reword the ticket, for example by naming what to build "
                     "rather than the criteria"]
    assert not [each for each in checks.notes(project / "lanes.yaml") if "plain pull request body" in each]


def test_on_a_plain_body_lane_check_refuses_a_ticket_whose_title_holds_a_refused_word(project):
    plain(project, ", words: [airlock]")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("title: Write the thing", "title: Write the thing for Airlock"))
    assert any("holds \"airlock\"" in each for each in checks.problems(project / "lanes.yaml"))


def test_on_a_plain_body_lane_that_refuses_only_words_a_criterion_id_in_a_ticket_is_not_refused(project):
    plain(project, ", words: [airlock]")
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Meet AC-01. Write the thing described"))
    assert not [each for each in checks.problems(project / "lanes.yaml") if "plain pull request body" in each]


def test_check_refuses_criteria_all_when_the_spec_does_not_name_every_criterion_id(project):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    footprint:  {criteria: all}\n    budgets:"))
    (project / "spec" / "SPEC.md").write_text("# The thing\n\nAC-01: it starts. AC-02: it stops.\n")
    found = [each for each in checks.problems(project / "lanes.yaml") if "criteria: all" in each]
    assert found == ["lane toy: criteria: all refuses every criterion id in a commit, so the spec must name each "
                     "one, and it does not name AC-03; a refusal would tell a worker an id it never read; use "
                     "criteria: true, or name them in the spec"]


def test_check_accepts_criteria_all_when_the_spec_names_every_criterion_id(project):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    footprint:  {criteria: all}\n    budgets:"))
    (project / "spec" / "SPEC.md").write_text("# The thing\n\nAC-01: it starts. AC-02: it stops.\n")
    (project / "spec" / "later.md").write_text("AC-03 comes later.\n")
    assert not [each for each in checks.problems(project / "lanes.yaml") if "criteria: all" in each]


def test_check_does_not_take_an_id_inside_a_longer_word_as_named_for_criteria_all(project):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    footprint:  {criteria: all}\n    budgets:"))
    (project / "spec" / "SPEC.md").write_text("AC-01, AC-02 and AC-030.\n")
    assert any("does not name AC-03;" in each for each in checks.problems(project / "lanes.yaml"))


def test_check_refuses_criteria_all_when_the_spec_holds_a_link(project):
    (project / "lanes.yaml").write_text(LANES.replace("    budgets:", "    footprint:  {criteria: all}\n    budgets:"))
    (project / "spec" / "SPEC.md").write_text("AC-01 AC-02 AC-03\n")
    (project / "spec" / "elsewhere.md").symlink_to(project / "lanes.yaml")
    assert any("criteria: all needs the spec folder read through" in each for each in checks.problems(project / "lanes.yaml"))


def test_a_ticket_with_no_criterion_or_refused_word_gets_no_note(project):
    plain(project)
    assert not [each for each in checks.notes(project / "lanes.yaml") if "plain pull request body" in each]


def test_a_lane_without_a_plain_body_gets_no_note_for_a_criterion_in_a_ticket(project):
    (project / "tickets" / "T-001.md").write_text(TICKET.replace("Write the thing described", "Meet AC-01. Write the thing described"))
    assert not [each for each in checks.notes(project / "lanes.yaml") if "plain pull request body" in each]


def many_tests(project, count):
    """Hidden tests about as long as a real product's, in the project's hidden-tests folder."""
    steps = "".join(f"  - run: thing\n    args: [play, '{n}']\n    stdin: '{{\"day\": {n}, \"moves\": [1, 2, 3]}}'\n    expect:\n"
                    f"      exit: 0\n      stdout:\n        json_has:\n          cash: {n}\n          day: {n}\n"
                    for n in range(40))
    for number in range(count):
        (project / "holdouts" / "scenarios" / f"many-{number:04d}.yaml").write_text(
            f"# hand-written: one of many\nid: many-{number:04d}\ncriteria: [AC-01]\nsteps:\n{steps}")


def test_check_on_a_lane_with_4000_hidden_tests_takes_less_than_20_seconds(project):
    import time
    many_tests(project, 4000)
    (project / ".airlock").mkdir()
    from airlock_engine.ledger import Ledger
    Ledger(project / ".airlock" / "ledger.db").close()   # so that the notes look at the hidden tests too
    began = time.monotonic()
    assert checks.problems(project / "lanes.yaml") == []
    checks.notes(project / "lanes.yaml")
    assert time.monotonic() - began < 20


def test_a_hidden_test_is_parsed_once_and_again_when_it_changes(project, monkeypatch):
    from airlock_engine import tickets
    parsed = []
    load = tickets.yaml.load
    monkeypatch.setattr(tickets.yaml, "load", lambda text, Loader: parsed.append(text) or load(text, Loader=Loader))
    file = project / "holdouts" / "scenarios" / "once.yaml"
    file.write_text("id: once\ncriteria: [AC-01]   # test_a_hidden_test_is_parsed_once\n")
    assert "AC-09" not in tickets.written_criteria(project / "holdouts")[0]
    tickets.written_criteria(project / "holdouts")
    assert sum("is_parsed_once" in each for each in parsed) == 1
    file.write_text("id: once\ncriteria: [AC-09]   # test_a_hidden_test_is_parsed_once\n")
    assert "AC-09" in tickets.written_criteria(project / "holdouts")[0]


def test_on_an_old_git_check_says_so_first_and_makes_no_finding_it_could_not_work_out(project, monkeypatch, capsys):
    """git here is a new one that refuses --no-lazy-fetch, as an older one does."""
    from airlock_engine import cli, gitio
    from airlock_sandbox import gitcheck
    from test_agreement_scenarios import project_with
    path = project_with(project)
    path.write_text(path.read_text().replace("readers:", "recheck: {model: claude-sonnet-5-5, usd: 0.30}\n      readers:", 1))
    stale = project / "answers" / "chunk-01" / "run-1"
    stale.mkdir(parents=True)
    (stale / "agreed.json").write_text('{"spec_hash": "sha256:00", "answers": {}}')
    (stale.parent / "latest").write_text("run-1")
    monkeypatch.setattr(gitcheck, "version", lambda: (2, 43))
    monkeypatch.setattr(gitio, "SAFE", ["--no-such-flag", *gitio.SAFE])
    assert cli.main(["check", "--lanes", str(path)]) == 2
    said = capsys.readouterr()
    assert said.err.splitlines()[0].startswith("git 2.43 is too old")
    assert said.out == f"note: {checks.SKIPPED}\n"
    assert checks.notes(path)[0] == checks.SKIPPED
    for line in [*said.err.splitlines(), *checks.notes(path)]:
        assert "every case will be read again" not in line and "not in a git checkout" not in line


def ledgered(project, *results):
    """Tickets T-001 to T-007, and a run in the ledger for each (ticket, result) given."""
    from airlock_engine.ledger import Ledger
    for number in range(1, 8):
        (project / "tickets" / f"T-00{number}.md").write_text(TICKET.replace("T-001", f"T-00{number}"))
    (project / ".airlock").mkdir(exist_ok=True)
    ledger = Ledger(project / ".airlock" / "ledger.db")
    for ticket, result in results:
        run_id = ledger.new_run(ticket, "toy", "sha256:graph")
        ledger.add(run_id, "stage_finished", {"stage": "intake", "iteration": 0, "signal": "accepted",
                                              "output": {"id": ticket, "gate": ["AC-03"]}})
        ledger.add(run_id, "graph_result", {"result": result, "reason": ""})
    ledger.close()


def placed(project):
    return [each for each in checks.notes(project / "lanes.yaml")
            if "next ticket" in each or "taken as done" in each or "not been delivered" in each]


def test_check_names_the_ticket_after_the_last_one_delivered_as_the_next(project):
    ledgered(project, ("T-005", "passed"))
    assert placed(project) == [
        "lane toy: 4 tickets with no run in this ledger (T-001 to T-004) come before the last one delivered, and are "
        "taken as done; name one to run it",
        "lane toy: the next ticket (T-006) carries 1 criterion from 1 delivered ticket"]


def test_a_ticket_after_the_last_delivered_that_was_tried_is_named_as_not_delivered(project):
    ledgered(project, ("T-001", "passed"), ("T-002", "failed"))
    assert placed(project) == [
        "lane toy: T-002 ran and has not been delivered; `airlock run` starts such a ticket again only when it is named",
        "lane toy: the next ticket (T-003) carries 1 criterion from 1 delivered ticket"]


@pytest.mark.parametrize("results, wanted", [([], "T-001"), ([("T-005", "passed")], "T-006"),
                                             ([("T-005", "failed")], "T-001"),
                                             ([("T-002", "passed"), ("T-003", "failed")], "T-004"),
                                             ([("T-007", "passed")], None)])
def test_airlock_run_starts_the_ticket_check_names(project, results, wanted):
    from airlock_engine import carry, control, lanes
    from airlock_engine.ledger import Ledger
    ledgered(project, *results)
    lane = lanes.load(project / "lanes.yaml").lanes["toy"]
    ledger = Ledger(project / ".airlock" / "ledger.db", readonly=True)
    try:
        assert carry.next_ticket([f"T-00{n}" for n in range(1, 8)], ledger, "toy").ticket == wanted
        if wanted is None:
            with pytest.raises(control.CannotStart, match="6 before the last one delivered never ran here"):
                control._ticket_file(lane, "toy", None, ledger)
        else:
            assert control._ticket_file(lane, "toy", None, ledger).name == f"{wanted}.md"
    finally:
        ledger.close()


class Base:
    """A forge whose base branch holds these files."""

    def __init__(self, files):
        self.files, self.asked = files, []

    def read_file(self, name, base, path):
        self.asked.append(path)
        return self.files.get(path)


SIZED = LANES.replace("    graph:      default\n", "    graph:      default\n    protected:  [check.sh, 'scripts/*']\n"
                      "    quality:    {size: {files: ['src/**'], skip: ['src/table.ts'], file_lines: 10}}\n")


def test_check_notes_a_file_over_the_limit_that_a_protected_file_names(project):
    (project / "lanes.yaml").write_text(SIZED)
    base = Base({"check.sh": "test --exclude='src/page.ts' ./src/short.ts src/table.ts src/gone.ts src/ ../src/up.ts\n",
                 "src/page.ts": "line\n" * 11, "src/short.ts": "line\n" * 10, "src/table.ts": "line\n" * 99})
    said = [each for each in checks.notes(project / "lanes.yaml", forges=lambda repo: base) if "quality.size" in each]
    assert said == ["lane toy: src/page.ts is 11 lines long, over quality.size's limit of 10, and check.sh, which is "
                    "protected, names it; a worker sent back to shorten it may not be able to split it: list it under "
                    "quality.size's skip"]
    assert base.asked == ["check.sh", "src/page.ts", "src/short.ts", "src/gone.ts"]


def test_a_base_branch_that_cannot_be_read_is_said_and_stops_nothing(project):
    (project / "lanes.yaml").write_text(SIZED)

    class Down(Base):
        def read_file(self, name, base, path):
            raise OSError("secret words")
    said = [each for each in checks.notes(project / "lanes.yaml", forges=lambda repo: Down({})) if "quality.size" in each]
    assert said == ["lane toy: whether a protected file names a file over quality.size's limit could not be asked (OSError)"]
