"""Package hosts through the real gateway: downloads get through, uploads and other hosts do not, and the
validator policy still has no network at all. No model and no credential is involved."""
import pytest

from airlock_sandbox import openshell, paths, policies

pytestmark = pytest.mark.sandbox

HOSTS = ["pypi.org", "files.pythonhosted.org"]
CODE = "curl -sS -m 20 -o /tmp/body -w '%{http_code}' "


def status(sb: str, rest: str) -> str:
    return openshell.exec(sb, ["sh", "-c", CODE + rest], timeout=60).stdout.decode().strip()[-3:]


@pytest.mark.parametrize("text", [policies.worker(packages=HOSTS), policies.build(HOSTS)], ids=["worker", "build"])
def test_a_package_host_can_be_downloaded_from_and_not_uploaded_to(tmp_path, text):
    file = tmp_path / "policy.yaml"
    file.write_text(text)
    with openshell.sandbox("airlock-pkg", image=paths.base(), policy=file) as sb:
        assert status(sb, "https://pypi.org/simple/six/") == "200"
        assert status(sb, "-I https://pypi.org/simple/six/") == "200"
        # The package index answers a POST to this path itself, so a 403 here is the proxy's refusal.
        assert status(sb, "-X POST -H 'Content-Type: text/xml' -d '<a/>' https://pypi.org/pypi") == "403"
        body = openshell.exec(sb, ["cat", "/tmp/body"]).stdout
        assert b"policy_denied" in body
        assert status(sb, "-X PUT -d x https://pypi.org/simple/six/") == "403"
        assert status(sb, "https://example.com/") == "000"
        installed = openshell.exec(sb, ["sh", "-c", "cd /tmp && export HOME=/tmp UV_CACHE_DIR=/tmp/uvc && uv venv -q v "
                                        "&& uv pip install -q --python v/bin/python six && v/bin/python -c 'import six'"],
                                   timeout=300)
        assert installed.returncode == 0, installed.stderr[-400:]


def test_the_test_sandbox_policy_reaches_no_package_host():
    with openshell.sandbox("airlock-pkg", image=paths.base(), policy=paths.POLICIES / "validator.yaml") as sb:
        assert status(sb, "https://pypi.org/simple/six/") == "000"
