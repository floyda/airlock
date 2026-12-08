"""The policies and provider profiles a sandbox is given: what a worker may read, and what reaches the model's host."""
import json
import re
import shutil
import subprocess

import pytest

from airlock_sandbox import paths


def read_only(name: str) -> list[str]:
    text = (paths.POLICIES / name).read_text()
    return [each.strip() for each in re.search(r"read_only: \[(.*)\]", text).group(1).split(",")]


def test_the_worker_may_read_python_and_not_the_harness():
    listed = read_only("worker.yaml")
    assert "/opt/python" in listed and "/opt" not in listed and not any(each.startswith("/opt/airlock") for each in listed)


def test_the_validator_still_reads_the_harness():
    assert "/opt" in read_only("validator.yaml")


def rules(profile) -> list[tuple[str, str]]:
    (endpoint,) = json.loads(profile.read_text())["endpoints"]
    assert "access" not in endpoint and endpoint["enforcement"] == "enforce"
    return [(each["allow"]["method"], each["allow"]["path"]) for each in endpoint["rules"]]


def test_both_model_providers_allow_only_the_paths_claude_code_uses():
    allowed = rules(paths.PROFILE)
    assert allowed == rules(paths.KEY_PROFILE)
    assert ("POST", "/v1/messages") in allowed
    assert all(path.startswith(("/v1/messages", "/api/", "/mcp-registry/")) for _, path in allowed)
    assert not any(path.startswith(("/v1/files", "/v1/messages/batches")) or path in ("/**", "/*", "/v1/*") for _, path in allowed)


# The nine pairs check 2 (docs/spikes/2026-12-05-piece4-checks.md) saw accepted and Claude Code use. Any change to
# what a worker may reach on the model's host is a change to this list.
MODEL_RULES = [
    ("POST", "/v1/messages"),
    ("HEAD", "/api/hello"),
    ("GET", "/api/hello"),
    ("GET", "/api/claude_code/settings"),
    ("GET", "/api/claude_code/policy_limits"),
    ("GET", "/api/claude_cli/bootstrap"),
    ("POST", "/api/event_logging/v2/batch"),
    ("POST", "/api/eval/*"),
    ("GET", "/mcp-registry/v0/servers"),
]


def test_both_model_providers_carry_exactly_the_nine_checked_rules():
    for profile in (paths.PROFILE, paths.KEY_PROFILE):
        (endpoint,) = json.loads(profile.read_text())["endpoints"]
        assert "access" not in endpoint and endpoint["enforcement"] == "enforce"
        assert [each for each in endpoint["rules"] if set(each) != {"allow"} or set(each["allow"]) != {"method", "path"}] == []
        assert rules(profile) == MODEL_RULES


def test_the_worker_policy_is_the_file_unless_a_meter_is_attached():
    from airlock_sandbox import policies
    plain = (paths.POLICIES / "worker.yaml").read_text()
    assert policies.worker() == plain
    metered = policies.worker(meter={"run_key": 'p:T-001-1 "quoted"', "hard_usd": 3.0})
    assert metered.startswith(plain) and "network_middlewares:" in metered
    assert f"middleware: {policies.METER}" in metered and 'include: ["api.anthropic.com"]' in metered
    assert 'config: {"run_key": "p:T-001-1 \\"quoted\\"", "hard_usd": 3.0}' in metered


def test_no_package_hosts_adds_nothing_to_either_policy():
    from airlock_sandbox import policies
    assert policies.package_rule(()) == ""
    assert policies.worker(packages=()) == (paths.POLICIES / "worker.yaml").read_text()
    assert policies.build() == (paths.POLICIES / "validator.yaml").read_text()


def test_each_package_host_is_opened_for_get_and_head_only_to_any_program():
    from airlock_sandbox import policies
    block = policies.package_rule(["packages.example", "files.packages.example"])
    assert block.startswith("network_policies:\n  airlock-packages:\n    name: airlock-packages\n")
    assert block.count("protocol: rest") == 2 and block.count("enforcement: enforce") == 2
    assert block.count('allow: {method: GET, path: "/**"}') == 2
    assert block.count('allow: {method: HEAD, path: "/**"}') == 2
    assert "POST" not in block and "access:" not in block
    assert '- host: "packages.example"' in block and '- host: "files.packages.example"' in block
    assert block.rstrip().endswith("binaries:\n      - path: \"/**\"")


def test_the_package_block_comes_before_the_meter_and_both_policies_carry_it():
    from airlock_sandbox import policies
    both = policies.worker(meter={"run_key": "k", "hard_usd": 1.0}, packages=["packages.example"])
    assert both.index("network_policies:") < both.index("network_middlewares:")
    assert 'include: ["api.anthropic.com"]' in both   # the meter still sees the model's host only
    assert policies.build(["packages.example"]).startswith((paths.POLICIES / "validator.yaml").read_text())


@pytest.mark.skipif(shutil.which("openshell") is None, reason="openshell is not installed")
def test_openshell_accepts_both_policies_with_package_hosts(tmp_path):
    from airlock_sandbox import policies
    for name, text in (("worker.yaml", policies.worker(packages=["packages.example"])),
                       ("build.yaml", policies.build(["packages.example", "files.packages.example"]))):
        (tmp_path / name).write_text(text)
        said = subprocess.run(["openshell", "policy", "lint", str(tmp_path / name)], capture_output=True, text=True)
        assert said.returncode == 0 and "Policy is valid" in said.stdout, said.stdout + said.stderr
