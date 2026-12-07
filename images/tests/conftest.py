import pytest


@pytest.fixture(autouse=True)
def owner_files_in_a_temporary_folder(request, monkeypatch, tmp_path_factory):
    """Owner locks go to a temporary folder, except in tests that use real sandboxes: those must share the
    machine's own folder, or their sweep would take another live run's sandboxes for strays."""
    if not any(request.node.get_closest_marker(each) for each in ("sandbox", "meter", "real")):
        monkeypatch.setenv("AIRLOCK_STATE", str(tmp_path_factory.mktemp("state")))
