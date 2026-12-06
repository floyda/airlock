import subprocess
import sys

from airlock_sandbox import owners

HOLD = ("import sys, time\nfrom airlock_sandbox import owners\n"
        "with owners.owned(sys.argv[1]):\n    print('held', flush=True)\n    time.sleep(60)\n")


def test_a_sandbox_is_owned_while_its_block_runs_and_not_after():
    assert owners.is_owned("airlock-worker-ab12") is False
    with owners.owned("airlock-worker-ab12"):
        assert owners.is_owned("airlock-worker-ab12") is True
    assert owners.is_owned("airlock-worker-ab12") is False
    assert not (owners.folder() / "airlock-worker-ab12").exists()


def test_strays_are_the_airlock_sandboxes_nobody_owns():
    with owners.owned("airlock-build-0001"):
        found = owners.strays(["airlock-build-0001", "airlock-test-0002", "someone-elses", "airlock-worker-0003"])
    assert found == ["airlock-test-0002", "airlock-worker-0003"]


def test_another_process_owning_a_sandbox_is_seen_and_its_death_frees_it():
    proc = subprocess.Popen([sys.executable, "-c", HOLD, "airlock-worker-cd34"], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline() == "held\n"
        assert owners.is_owned("airlock-worker-cd34") is True
        assert owners.strays(["airlock-worker-cd34"]) == []
        proc.kill()                      # the lock goes with the process, whatever it was doing
        proc.wait()
        assert owners.strays(["airlock-worker-cd34"]) == ["airlock-worker-cd34"]
    finally:
        proc.kill()
        proc.wait()


def test_a_name_that_is_not_a_plain_name_is_never_a_path():
    assert owners.is_owned("../../etc/passwd") is False
    assert owners.strays(["airlock-../x", "airlock-ok"]) == ["airlock-ok"]
