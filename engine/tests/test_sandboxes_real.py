"""What the engine's real sandbox adapter hands the sandbox package: images, package hosts, and no more."""
from pathlib import Path

from airlock_sandbox import paths, policies

from airlock_engine import sandboxes


def _validated(monkeypatch, **said):
    seen: dict = {}
    monkeypatch.setattr(sandboxes.launcher, "validate", lambda **kwargs: seen.update(kwargs) or 0)
    sandboxes.Real().validate(bundle=Path("b"), build_cmd="sh build.sh", built_dir="out", holdouts=Path("h"),
                              out=Path("o"), label="x", test_limit=60, max_mb=1, on_start=lambda *a: None, **said)
    return seen


def _opened(monkeypatch, **said):
    seen: dict = {}
    monkeypatch.setattr(sandboxes.session, "open_worker", lambda **kwargs: seen.update(kwargs))
    sandboxes.Real().open_worker(bundle=Path("b"), branch="t", identity=("n", "e"), spec=Path("s"), credential=None,
                                 on_start=lambda name: None, **said)
    return seen


def test_validate_opens_the_package_hosts_to_the_build_sandbox_only(monkeypatch):
    seen = _validated(monkeypatch, build_image="airlock-layer:d", test_image="airlock-layer:r",
                      packages=("packages.example",), build_limit=99)
    assert policies.package_rule(["packages.example"]) in seen["build_policy"]
    assert (seen["image"], seen["test_image"], seen["build_limit"]) == ("airlock-layer:d", "airlock-layer:r", 99)
    assert not any("policy" in key for key in seen if key != "build_policy")   # the test sandbox has no policy argument


def test_validate_with_no_packages_and_no_images_changes_nothing(monkeypatch):
    seen = _validated(monkeypatch)
    assert seen["build_policy"] is None and seen["test_image"] is None and seen["image"] == paths.DEFAULT_IMAGE


def test_open_worker_passes_the_image_and_a_policy_holding_the_package_hosts(monkeypatch):
    seen = _opened(monkeypatch, image="airlock-layer:d", packages=("packages.example",))
    assert seen["image"] == "airlock-layer:d"
    assert policies.package_rule(["packages.example"]) in seen["policy"]


def test_open_worker_with_nothing_special_uses_the_base_image_and_the_policy_file(monkeypatch):
    seen = _opened(monkeypatch)
    assert seen["image"] == paths.DEFAULT_IMAGE and seen["policy"] is None
    assert sandboxes.Real().policy(None) is None
