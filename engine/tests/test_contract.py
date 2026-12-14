"""The project contract: the document, the worker's brief and the committed copy all come from one place."""
from pathlib import Path

from airlock_engine import contract, lanes
from engine_helpers import LANES

DOC = Path(__file__).resolve().parents[2] / "docs" / "project-contract.md"


def lane(project, extra: str = "") -> lanes.Lane:
    (project / "lanes.yaml").write_text(LANES.replace("    graph:      default\n", f"{extra}    graph:      default\n", 1))
    return lanes.load(project / "lanes.yaml").lanes["toy"]


def test_the_committed_document_is_what_the_contract_renders():
    assert DOC.read_text() == contract.document(), "run: uv run python -m airlock_engine.contract > docs/project-contract.md"


def test_the_document_has_a_section_for_every_rule_and_every_rule_speaks_to_people():
    text = contract.document()
    for rule in contract.RULES:
        assert f"## {rule.title}\n" in text and rule.people.strip() in text


def test_the_brief_for_a_bare_lane_gives_the_build_the_built_folder_and_that_there_is_no_network(project):
    said = contract.brief(lane(project), [("thing", "bin/thing")])
    assert "`sh build.sh`" in said and "`out`" in said and "200 MB" in said
    assert "- `thing`: `out/bin/thing`" in said
    assert "there is no network, and the build has none at all" in said and "image definition" not in said and "lock file" not in said


def test_the_brief_names_the_package_hosts_the_lock_file_and_the_image_definitions_when_the_lane_has_them(project):
    said = contract.brief(lane(project, "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n"
                                        "    packages:   [packages.example, files.packages.example]\n"
                                        "    lock:       deps.lock\n"), [])
    assert "`packages.example`, `files.packages.example`" in said and "downloads only" in said
    assert "`deps.lock`" in said and "there is no network" not in said and "over HTTPS" in said
    assert "`images/dev.Dockerfile`" in said and "`images/run.Dockerfile`" in said
    assert "only after a person has merged it" in said
    assert "tests start these programs" not in said      # no entry points were given


def test_the_brief_leaves_no_placeholder_unfilled_and_every_line_is_a_rule_s(project):
    said = contract.brief(lane(project, "    packages:   [packages.example]\n"), [("thing", "bin/thing")])
    assert "{" not in said and "}" not in said and said.endswith("\n")


def test_the_brief_does_not_say_the_build_can_reach_the_model(project):
    said = contract.brief(lane(project, "    packages:   [packages.example]\n"), [])
    assert "from the build, and from you only the model you are running on" in said


def test_the_document_says_the_worker_reaches_its_model_and_the_build_and_the_tests_do_not():
    (hosts,) = [rule.people for rule in contract.RULES if rule.title == "Package hosts"]
    assert "Nothing else on the network is reachable" not in hosts and "has no network at all" not in hosts
    assert "the worker reaches only the model it runs on, through the credential's provider" in hosts
    assert "the build reaches nothing else" in hosts and "the test sandbox has no network" in hosts


def test_with_host_images_the_worker_is_not_told_it_may_change_the_images(project):
    (project / "imgs").mkdir()
    said = contract.brief(lane(project, "    images:     {dev: imgs/dev.Dockerfile, run: imgs/run.Dockerfile}\n"
                                        "    footprint:  {images: host}\n"), [])
    assert "image definition" not in said and "imgs/" not in said


def test_the_brief_has_the_fixed_sentence_when_words_or_criteria_is_set(project):
    for footprint in ("{words: [zqxplanted]}", "{criteria: true}"):
        said = contract.brief(lane(project, f"    footprint:  {footprint}\n"), [])
        assert contract.NAMING in said and "zqxplanted" not in said
    assert contract.NAMING not in contract.brief(lane(project, "    footprint:  {body: plain}\n"), [])
    assert contract.NAMING not in contract.brief(lane(project), [])


def test_with_footprint_set_the_contract_the_worker_is_given_does_not_name_the_tool(project):
    said = contract.brief(lane(project, "    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}\n"
                                        "    packages:   [packages.example]\n    lock:       deps.lock\n"
                                        "    footprint:  {words: [airlock], criteria: true}\n"),
                          [("thing", "bin/thing")])
    assert "airlock" not in said.casefold() and "/opt/" not in said


def test_the_prompts_a_worker_is_given_do_not_name_the_tool():
    from airlock_engine import crossing
    for name in ("implement.md", "repair.md"):
        assert "airlock" not in (crossing.PROMPTS / name).read_text().casefold()


def test_the_contract_in_the_docs_still_names_the_tool():
    assert "airlock" in contract.document()


def test_the_brief_tells_the_worker_it_can_run_the_build_itself_and_where_a_tool_to_check_its_work_belongs(project):
    said = " ".join(contract.brief(lane(project), []).split())
    assert "You run in the same image as the build, so you can run `sh build.sh`" in said
    assert "belongs in the dev image, never in the image the program is tested in" in said
