"""The policies and provider profiles a sandbox is given: what a worker may read, and what reaches the model's host."""
import json
import re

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
