"""The provider profiles a worker sandbox is given: what they let through to the model's host."""
import json

from airlock_sandbox import paths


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
