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
