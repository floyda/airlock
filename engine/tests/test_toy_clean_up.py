"""The real toy tests leave the toy repository as they found it, and will not start on a branch an earlier run left.
Here with a fake gh and a fake glab: nothing is asked of GitHub or GitLab."""
import json
import subprocess

import pytest

from airlock_engine import lanes
from toy_clean_up import TOY, Started, cleaned_up, gitlab_lanes, refuse_if_left

REPO = "owner/toy"


class FakeGh:
    """gh as the clean-up uses it: branches by prefix, deleting one, and the pull requests of a branch."""

    def __init__(self, branches=(), prs=(), broken=()):
        self.branches = set(branches)
        self.prs = [dict(each) for each in prs]   # {"number", "branch", "state"}
        self.broken = set(broken)                 # first words of the calls that fail
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if " ".join(args[:2]) in self.broken:
            raise subprocess.CalledProcessError(1, ["gh", *args], stderr="HTTP 502")
        match args:
            case ("api", "-X", "DELETE", ref):
                self.branches.discard(ref.removeprefix(f"repos/{REPO}/git/refs/heads/"))
                return ""
            case ("api", ref):
                prefix = ref.removeprefix(f"repos/{REPO}/git/matching-refs/heads/")
                return json.dumps([{"ref": f"refs/heads/{each}"} for each in sorted(self.branches)
                                   if each.startswith(prefix)])
            case ("pr", "list", "--repo", _, "--head", branch, "--state", "open", "--json", "number"):
                return json.dumps([{"number": each["number"]} for each in self.prs
                                   if each["branch"] == branch and each["state"] == "open"])
            case ("pr", "close", number, "--repo", _):
                for each in self.prs:
                    if each["number"] == int(number):
                        each["state"] = "closed"
                return ""
        raise AssertionError(f"the fake gh was not expecting {args}")


def delivered(gh, run_id="T-001-1", number=12):
    """What a run that got as far as its pull request leaves on the forge."""
    gh.branches.add(f"ticket/{run_id}")
    gh.prs.append({"number": number, "branch": f"ticket/{run_id}", "state": "open"})


def test_a_run_that_passes_leaves_no_pull_request_open_and_no_branch():
    gh = FakeGh()
    with cleaned_up(REPO, gh) as started:
        started("T-001-1")
        delivered(gh)
    assert gh.branches == set() and [each["state"] for each in gh.prs] == ["closed"]


def test_a_run_whose_assertion_fails_is_cleaned_up_and_still_fails():
    gh = FakeGh()
    with pytest.raises(AssertionError, match="the gate did not pass"):
        with cleaned_up(REPO, gh) as started:
            started("T-001-1")
            delivered(gh)
            raise AssertionError("the gate did not pass")
    assert gh.branches == set() and [each["state"] for each in gh.prs] == ["closed"]


def test_a_run_that_raises_is_cleaned_up_and_its_exception_kept():
    gh = FakeGh()
    with pytest.raises(RuntimeError, match="the worker crashed"):
        with cleaned_up(REPO, gh) as started:
            started("T-001-1")
            gh.branches.add("ticket/T-001-1")   # pushed, and stopped before its pull request
            raise RuntimeError("the worker crashed")
    assert gh.branches == set()


def test_nothing_is_asked_of_the_forge_when_no_run_was_started():
    gh = FakeGh(branches={"ticket/T-001-1"})
    with pytest.raises(RuntimeError):
        with cleaned_up(REPO, gh):
            raise RuntimeError("the lane file could not be read")
    assert gh.calls == [] and gh.branches == {"ticket/T-001-1"}


def test_only_the_branch_of_the_run_started_is_removed():
    gh = FakeGh(branches={"ticket/T-001-10", "main"},
                prs=[{"number": 3, "branch": "ticket/T-001-10", "state": "open"}])
    with cleaned_up(REPO, gh) as started:
        started("T-001-1")
        delivered(gh, number=12)
    assert gh.branches == {"ticket/T-001-10", "main"}
    assert {each["number"]: each["state"] for each in gh.prs} == {3: "open", 12: "closed"}


def test_a_clean_up_that_fails_does_not_hide_the_failure_of_the_test():
    gh = FakeGh(broken={"pr close"})
    with pytest.raises(AssertionError, match="the gate did not pass") as raised:
        with cleaned_up(REPO, gh) as started:
            started("T-001-1")
            delivered(gh)
            raise AssertionError("the gate did not pass")
    assert any("ticket/T-001-1" in note and "clean" in note for note in raised.value.__notes__)


def test_a_clean_up_that_fails_after_a_pass_fails_the_test():
    gh = FakeGh(broken={"pr close"})
    with pytest.raises(subprocess.CalledProcessError):
        with cleaned_up(REPO, gh) as started:
            started("T-001-1")
            delivered(gh)


def test_a_branch_left_by_an_earlier_run_stops_the_test_before_it_starts_and_is_named():
    gh = FakeGh(branches={"ticket/T-001-1", "main"})
    with pytest.raises(pytest.fail.Exception, match=r"owner/toy already has the branch ticket/T-001-1\b"):
        refuse_if_left(REPO, "T-001", gh)
    assert gh.branches == {"ticket/T-001-1", "main"}   # it is not removed: whoever left it may still want it


def test_with_no_branch_of_the_ticket_on_the_forge_the_test_starts():
    gh = FakeGh(branches={"main", "ticket/T-002-1"})
    refuse_if_left(REPO, "T-001", gh)


def test_started_keeps_the_run_id_it_is_given():
    started = Started()
    assert started.run_id is None
    started("T-001-2")
    assert started.run_id == "T-001-2"


PROJECT = "owner/sub/toy"
ID = "projects/owner%2Fsub%2Ftoy"


class FakeGlab:
    """glab as the clean-up uses it, through `glab api` on gitlab.com: branches by search, deleting one, and the
    open merge requests of a branch, closed with a JSON body."""

    def __init__(self, branches=(), mrs=(), broken=()):
        self.branches = set(branches)
        self.mrs = [dict(each) for each in mrs]   # {"iid", "branch", "state"}
        self.broken = set(broken)                 # methods whose calls fail
        self.calls = []
        self.bodies = []

    def __call__(self, *args):
        self.calls.append(args)
        assert args[:3] == ("api", "--hostname", "gitlab.com"), args
        method, where, rest = args[4], args[5], args[6:]
        if method in self.broken:
            raise subprocess.CalledProcessError(1, ["glab", *args], stderr="502 Bad Gateway")
        match method, where.partition("?"):
            case "GET", (path, _, query) if path == f"{ID}/repository/branches":
                assert query.startswith("search=%5Eticket%2F"), query
                prefix = query.removeprefix("search=%5E").split("&")[0].replace("%2F", "/")
                return json.dumps([{"name": each} for each in sorted(self.branches) if each.startswith(prefix)])
            case "GET", (path, _, query) if path == f"{ID}/merge_requests":
                branch = dict(part.split("=") for part in query.split("&"))["source_branch"].replace("%2F", "/")
                assert "state=opened" in query, query
                return json.dumps([{"iid": each["iid"]} for each in self.mrs
                                   if each["branch"] == branch and each["state"] == "opened"])
            case "PUT", (path, _, _):
                assert rest[0] == "--input" and rest[2:] == ("-H", "Content-Type: application/json"), rest
                with open(rest[1]) as file:
                    self.bodies.append(json.load(file))
                for each in self.mrs:
                    if path == f"{ID}/merge_requests/{each['iid']}":
                        each["state"] = "closed"
                return "{}"
            case "DELETE", (path, _, _):
                self.branches.discard(path.removeprefix(f"{ID}/repository/branches/").replace("%2F", "/"))
                return ""
        raise AssertionError(f"the fake glab was not expecting {args}")


def merge_requested(glab, run_id="T-001-1", iid=7):
    glab.branches.add(f"ticket/{run_id}")
    glab.mrs.append({"iid": iid, "branch": f"ticket/{run_id}", "state": "opened"})


def test_on_gitlab_a_run_that_passes_leaves_no_merge_request_open_and_no_branch():
    glab = FakeGlab()
    with cleaned_up(PROJECT, glab, forge="gitlab") as started:
        started("T-001-1")
        merge_requested(glab)
    assert glab.branches == set() and [each["state"] for each in glab.mrs] == ["closed"]
    assert glab.bodies == [{"state_event": "close"}]


def test_on_gitlab_a_run_whose_assertion_fails_is_cleaned_up_and_still_fails():
    glab = FakeGlab()
    with pytest.raises(AssertionError, match="the gate did not pass"):
        with cleaned_up(PROJECT, glab, forge="gitlab") as started:
            started("T-001-1")
            merge_requested(glab)
            raise AssertionError("the gate did not pass")
    assert glab.branches == set() and [each["state"] for each in glab.mrs] == ["closed"]


def test_on_gitlab_only_the_branch_of_the_run_started_is_removed():
    glab = FakeGlab(branches={"ticket/T-001-10", "main"}, mrs=[{"iid": 3, "branch": "ticket/T-001-10", "state": "opened"}])
    with cleaned_up(PROJECT, glab, forge="gitlab") as started:
        started("T-001-1")
        merge_requested(glab, iid=12)
    assert glab.branches == {"ticket/T-001-10", "main"}
    assert {each["iid"]: each["state"] for each in glab.mrs} == {3: "opened", 12: "closed"}


def test_on_gitlab_a_clean_up_that_fails_does_not_hide_the_failure_of_the_test():
    glab = FakeGlab(broken={"PUT"})
    with pytest.raises(AssertionError, match="the gate did not pass") as raised:
        with cleaned_up(PROJECT, glab, forge="gitlab") as started:
            started("T-001-1")
            merge_requested(glab)
            raise AssertionError("the gate did not pass")
    assert any("ticket/T-001-1" in note and "clean" in note for note in raised.value.__notes__)


def test_on_gitlab_nothing_is_asked_when_no_run_was_started():
    glab = FakeGlab(branches={"ticket/T-001-1"})
    with pytest.raises(RuntimeError):
        with cleaned_up(PROJECT, glab, forge="gitlab"):
            raise RuntimeError("the lane file could not be read")
    assert glab.calls == []


def test_on_gitlab_a_branch_left_by_an_earlier_run_stops_the_test_before_it_starts_and_is_named():
    glab = FakeGlab(branches={"ticket/T-001-1", "main"})
    with pytest.raises(pytest.fail.Exception, match=r"owner/sub/toy already has the branch ticket/T-001-1\b"):
        refuse_if_left(PROJECT, "T-001", glab, forge="gitlab")
    assert glab.branches == {"ticket/T-001-1", "main"}
    refuse_if_left(PROJECT, "T-002", glab, forge="gitlab")


def test_the_gitlab_toy_lane_file_is_written_for_the_project_with_the_toy_s_own_folders(tmp_path):
    written = gitlab_lanes("someone/airlock-toy", tmp_path)
    config = lanes.load(written)
    lane = config.lanes["toy"]
    assert written.parent == tmp_path and lane.repo.forge == "gitlab" and lane.repo.name == "someone/airlock-toy"
    assert lane.repo.gitlab_host == "gitlab.com" and lane.repo.pipeline_rule == "on_pass"
    assert lane.spec == TOY / "spec" and lane.holdouts == TOY / "holdouts" and lane.tickets == TOY / "tickets"
    assert lane.credential.kind == "subscription"
    assert [each for each in lanes.problems(config) if "spec" in each] == []


def test_the_gitlab_example_lane_file_names_no_project_of_anyone_s():
    text = (TOY / "lanes-gitlab.yaml").read_text()
    assert "OWNER/airlock-toy" in text and lanes.load(TOY / "lanes-gitlab.yaml").lanes["toy"].repo.forge == "gitlab"
