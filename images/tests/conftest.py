import pytest


@pytest.fixture(autouse=True)
def owner_files_in_a_temporary_folder(request, monkeypatch, tmp_path_factory):
    """Owner locks go to a temporary folder, except in tests that use real sandboxes: those must share the
    machine's own folder, or their sweep would take another live run's sandboxes for strays."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def no_base_image_chosen_beforehand(monkeypatch):
    """A lane file that names a base image chooses it for the rest of the process: each test starts with none."""
    from airlock_sandbox import paths
    monkeypatch.setattr(paths, "_chosen", None)
    monkeypatch.delenv("AIRLOCK_IMAGE", raising=False)
