"""How `openshell sandbox exec` runs commands: no login profile, arguments intact, create-time variables set."""
import json
import subprocess

import pytest

from airlock_sandbox import openshell, paths

pytestmark = pytest.mark.sandbox

POLICY = paths.POLICIES / "validator.yaml"
MARKER = "/tmp/airlock-profile-marker"
PRINT_ARGV = "import json, sys; print(json.dumps(sys.argv[1:]))"


def marker_exists(sb: str) -> bool:
    return openshell.exec(sb, ["test", "-e", MARKER]).returncode == 0


def test_a_login_profile_is_not_run_by_exec():
    with openshell.sandbox("airlock-prof", image=paths.IMAGE, policy=POLICY) as sb:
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
    with openshell.sandbox("airlock-argv", image=paths.IMAGE, policy=POLICY) as sb:
        proc = openshell.exec(sb, ["python3", "-c", PRINT_ARGV, *args])
    assert proc.returncode == 0, proc.stderr.decode()
    assert json.loads(proc.stdout) == args


def test_a_variable_set_at_create_time_is_visible_to_exec():
    value = "dummy-visible-value-123"
    with openshell.sandbox("airlock-envt", image=paths.IMAGE, policy=POLICY,
                           env={"AIRLOCK_TEST_VAR": value}) as sb:
        proc = openshell.exec(sb, ["sh", "-c", 'printf %s "$AIRLOCK_TEST_VAR"'])
    assert proc.returncode == 0
    assert proc.stdout == value.encode()
