"""A feedback round on the toy GitLab project under pipelines: gate, where the base branch holds GitLab's recommended
workflow rules: no branch pipeline while the branch has an open merge request (issue 40). The first round's gate
judges a branch pipeline; the feedback round's judges the merge request's. Spends money and opens a merge request,
which it closes again, with its branch, however the test ends.

The project's path is read from AIRLOCK_GITLAB_TOY (group/project on gitlab.com). Its base branch is
AIRLOCK_GITLAB_RULES (default gate-rules): when the project has no such branch, the test makes it from main with its
.gitlab-ci.yml (made or replaced) holding those rules and one job, and leaves it there for the next run."""
import json
import os
from pathlib import Path

import pytest
import yaml
from airlock_engine import control
from airlock_engine.ledger import Ledger
from airlock_engine.summary import summarise
from toy_clean_up import _lab, _quoted, cleaned_up, gitlab_lanes, glab, refuse_if_left

pytestmark = pytest.mark.real

PROJECT = os.environ.get("AIRLOCK_GITLAB_TOY", "")
BASE = os.environ.get("AIRLOCK_GITLAB_RULES", "gate-rules")
TOY = Path(__file__).resolve().parents[2] / "examples" / "toy"
# GitLab's "Branch pipelines and merge request pipelines" template, and one job that passes.
RULES = """workflow:
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH && $CI_OPEN_MERGE_REQUESTS
      when: never
    - if: $CI_COMMIT_BRANCH

check:
  image: alpine:3.20
  script:
    - echo "the project's own check"
"""
FEEDBACK = "Add a one-line comment at the top of build.sh that says what it builds.\n"


def based_on_rules() -> None:
    """The base branch with the rules, made from main once."""
    listed = json.loads(_lab(glab, "GET", f"projects/{_quoted(PROJECT)}/repository/branches"
                                          f"?search={_quoted(BASE)}&per_page=100"))
    if any(each.get("name") == BASE for each in listed):
        return
    on_main = json.loads(_lab(glab, "GET", f"projects/{_quoted(PROJECT)}/repository/tree?ref=main&per_page=100"))
    action = "update" if any(each.get("path") == ".gitlab-ci.yml" for each in on_main) else "create"
    _lab(glab, "POST", f"projects/{_quoted(PROJECT)}/repository/commits",
         {"branch": BASE, "start_branch": "main",
          "commit_message": "CI: GitLab's recommended workflow rules, for airlock's gate test",
          "actions": [{"action": action, "file_path": ".gitlab-ci.yml", "content": RULES}]})


def gate_lanes(folder: Path) -> Path:
    """The GitLab toy lane, on the rules branch, with pipelines: gate and the toy's gate graph."""
    path = gitlab_lanes(PROJECT, folder)
    config = yaml.safe_load(path.read_text())
    lane = config["lanes"]["toy"]
    lane["repo"] = {**lane["repo"], "base": BASE, "pipelines": "gate"}
    lane["graph"] = "gate"
    config["graphs"]["gate"] = yaml.safe_load((TOY / "lanes.yaml").read_text())["graphs"]["gate"]
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return path


@pytest.mark.skipif(not PROJECT, reason="set AIRLOCK_GITLAB_TOY to the toy project's path on gitlab.com")
def test_a_feedback_round_under_the_recommended_rules_is_judged_on_the_merge_request_s_pipeline(tmp_path):
    refuse_if_left(PROJECT, "T-001", forge="gitlab")
    based_on_rules()
    lane_file = gate_lanes(tmp_path)
    said = tmp_path / "feedback.md"
    said.write_text(FEEDBACK)
    with cleaned_up(PROJECT, forge="gitlab") as started:
        run_id, result, reason = control.start(lane_file, "toy", "T-001", on_run=started)
        assert (result, reason) == ("passed", "")
        result, reason = control.feedback(lane_file, run_id, said)
        assert (result, reason) == ("passed", "")
        log = Ledger(tmp_path / ".airlock" / "ledger.db", readonly=True).events(run_id)
        kinds = [e.body.get("kind") for e in log if e.kind == "pipeline_started"]
        # Before the first delivery no merge request is open: a branch pipeline. After it, the merge request's, and
        # never a branch pipeline (the rules would refuse one). On GitLab's free tier it is never merged results.
        later = [kind for kind in kinds if kind != "branch"]
        assert kinds[0] == "branch" and later and kinds[-len(later):] == later
        assert set(later) <= {"merge_request", "merged_result"}
        gated = [e.body["signal"] for e in log if e.kind == "stage_finished" and e.body["stage"] == "pipeline"]
        assert gated[-1] == "passed"
        assert 0 < summarise(log).cost_usd < 3.0
