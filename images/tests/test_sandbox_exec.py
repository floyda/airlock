"""How `openshell sandbox exec` runs commands: no login profile, arguments intact, create-time variables set."""
import json
import subprocess
import time

import pytest

from airlock_sandbox import openshell, paths

pytestmark = pytest.mark.sandbox

POLICY = paths.POLICIES / "validator.yaml"
MARKER = "/tmp/airlock-profile-marker"
PRINT_ARGV = "import json, sys; print(json.dumps(sys.argv[1:]))"


def marker_exists(sb: str) -> bool:
    return openshell.exec(sb, ["test", "-e", MARKER]).returncode == 0


def test_a_login_profile_is_not_run_by_exec():
    with openshell.sandbox("airlock-prof", image=paths.base(), policy=POLICY) as sb:
        openshell.exec(sb, ["sh", "-c", f'echo "touch {MARKER}" > /sandbox/.profile'])
        # Control: the default exec, without --no-login-shell, does source the profile.
        subprocess.run(["openshell", "sandbox", "exec", "-n", sb, "--no-tty", "--", "true"],
                       check=True, capture_output=True)
        assert marker_exists(sb), "the control did not run the profile, so this test proves nothing"
        openshell.exec(sb, ["rm", "-f", MARKER])
        assert openshell.exec(sb, ["true"]).returncode == 0
        assert not marker_exists(sb)


def test_arguments_with_spaces_quotes_and_dollars_arrive_unchanged():
    args = ["a b", 'q"x', "$HOME", "x'y", "", "back\\slash", "*", "--flag=$(id)"]
    with openshell.sandbox("airlock-argv", image=paths.base(), policy=POLICY) as sb:
        proc = openshell.exec(sb, ["python3", "-c", PRINT_ARGV, *args])
    assert proc.returncode == 0, proc.stderr.decode()
    assert json.loads(proc.stdout) == args


def test_a_variable_set_at_create_time_is_visible_to_exec():
    value = "dummy-visible-value-123"
    with openshell.sandbox("airlock-envt", image=paths.base(), policy=POLICY,
                           env={"AIRLOCK_TEST_VAR": value}) as sb:
        proc = openshell.exec(sb, ["sh", "-c", 'printf %s "$AIRLOCK_TEST_VAR"'])
    assert proc.returncode == 0
    assert proc.stdout == value.encode()


def test_a_sandbox_whose_main_process_is_killed_says_why():
    with pytest.raises(openshell.SandboxError, match="MainProcessFailed") as caught:
        with openshell.sandbox("airlock-dies", image=paths.base(), policy=POLICY) as sb:
            openshell.exec(sb, ["pkill", "-x", "tail"])
            for _ in range(20):   # the gateway notices a moment later
                proc = openshell.exec(sb, ["true"])
                if proc.returncode != 0:
                    break
                time.sleep(0.5)
            raise openshell.SandboxError(proc.stderr.decode().strip())
    assert "phase Error" in str(caught.value)


def test_a_worker_killing_sleep_does_not_kill_the_sandbox():
    with openshell.sandbox("airlock-sleep", image=paths.base(), policy=POLICY) as sb:
        started = openshell.exec(sb, ["sh", "-c", "sleep 60 >/dev/null 2>&1 & sleep 1; pgrep -x sleep"])
        assert started.returncode == 0 and started.stdout.strip(), "the control found no sleep to kill"
        openshell.exec(sb, ["pkill", "-x", "sleep"])
        assert openshell.exec(sb, ["true"]).returncode == 0
        assert openshell.state_note(sb) == ""


def test_output_reaches_the_host_while_the_command_is_still_running():
    with openshell.sandbox("airlock-stream", image=paths.base(), policy=POLICY) as sb:
        seen: list[float] = []
        started = time.monotonic()
        result = openshell.stream(sb, ["sh", "-c", "echo a; sleep 3; echo b"],
                                  on_line=lambda line: seen.append(time.monotonic() - started))
    assert result.returncode == 0 and len(seen) == 2 and seen[1] - seen[0] > 2


def test_the_gateway_accepts_both_provider_profiles_as_written(tmp_path):
    # Lint refuses an id the gateway already holds, so each file is linted under another id. Lint registers nothing.
    for profile in (paths.PROFILE, paths.KEY_PROFILE):
        copy = tmp_path / profile.name
        copy.write_text(json.dumps(json.loads(profile.read_text()) | {"id": f"{profile.stem}-lint"}))
        openshell._checked("profile", "lint", "-f", str(copy))


def test_the_built_image_says_which_harness_it_holds_and_the_harness_in_it_agrees():
    from airlock_sandbox import image
    assert image.stale() is None, "rebuild the image first: uv run airlock-sandbox build-image"
    code = "from airlock_harness import scorecard; print(scorecard.source_hash())"
    with openshell.sandbox("airlock-img", image=paths.base(), policy=paths.POLICIES / "validator.yaml") as sb:
        inside = openshell.exec(sb, ["/opt/airlock/venv/bin/python", "-c", code]).stdout.decode().strip()
        tools = openshell.exec(sb, ["sh", "-c", "python3 --version; node --version; claude --version; uv --version"])
    assert inside == image.inspect()["harness_hash"] == image.harness_hash()
    said = tools.stdout.decode()
    assert "Python 3.14.7" in said and "v22.11.0" in said and "2.1.314" in said and "uv 0.12.13" in said


def test_a_metered_worker_policy_is_one_openshell_accepts(tmp_path):
    from airlock_sandbox import policies
    file = tmp_path / "worker.yaml"
    file.write_text(policies.worker(meter={"run_key": "p:T-001-1", "hard_usd": 3.0}))
    openshell._checked("policy", "lint", str(file))          # offline: no gateway, no meter needed
