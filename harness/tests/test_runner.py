import os
import signal
import time

import pytest

from airlock_harness import runner


@pytest.fixture
def run(project, tmp_path):
    hold = project.load()
    counter = iter(range(1000))

    def go(**over):
        scratch = tmp_path / f"scratch-{next(counter)}"
        outcome = runner.run_scenario(project.scenario(**over), hold, project.build, scratch)
        return outcome, scratch

    return go


def step(**over):
    base = {"run": "greet", "args": ["anyone"], "env": {"NAMES_CMD": "{twin:names}"}}
    return base | over


def test_a_matching_scenario_passes(run):
    outcome, _ = run()
    assert outcome == runner.Outcome("pass")


def test_wrong_output_fails_and_names_the_step(run):
    outcome, _ = run(steps=[step(expect={"stdout": {"json": {"hello": "Mars"}}})])
    assert outcome == runner.Outcome("fail", 1, "stdout: differs from the expected JSON")


def test_output_that_is_not_utf8_fails_the_scenario(run, project, write_exec):
    write_exec(project.build / "bin" / "greet", "#!/bin/sh\nprintf '\\377\\376\\n'\n")
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "stdout: is not JSON")


def test_wrong_exit_status_fails(run):
    outcome, _ = run(steps=[step(expect={"exit": 4})])
    assert outcome == runner.Outcome("fail", 1, "exit status 0, expected 4")


def test_twin_settings_reach_the_twin(run):
    outcome, _ = run(twin_env={"names": {"TWIN_NAME": "Ada"}},
                     steps=[step(expect={"stdout": {"json": {"hello": "Ada"}}})])
    assert outcome.result == "pass"


def test_twin_calls_are_checked_per_step(run):
    ok, _ = run(steps=[step(expect={"twin_calls": {"names": [{"args": ["anyone"]}]}}),
                       step(expect={"twin_calls": {"names": [{"args": ["anyone"], "stdin": ""}]}})])
    assert ok.result == "pass"
    wrong_args, _ = run(steps=[step(expect={"twin_calls": {"names": [{"args": ["someone"]}]}})])
    assert wrong_args == runner.Outcome("fail", 1, "twin names: call 1: arguments differ")
    not_expected, _ = run(steps=[step(expect={"twin_calls": {"names": []}})])
    assert not_expected == runner.Outcome("fail", 1, "twin names: received 1 calls, expected 0")


def test_a_failing_twin_is_an_error_not_a_fail(run):
    outcome, _ = run(steps=[step(args=["crash"])])
    assert outcome == runner.Outcome("error", 1, "twin names failed")


def test_a_twin_saying_no_is_not_an_error(run):
    outcome, _ = run(steps=[step(args=["nobody"], expect={"exit": 1, "stdout": {"json": {"error": "NO_NAME"}}})])
    assert outcome.result == "pass"


def test_files_fixtures_and_saved_output_carry_between_steps(run):
    outcome, scratch = run(steps=[
        step(save_stdout="kept/out.json"),
        {"run": "show", "args": ["kept/out.json"], "expect": {"stdout": {"json": {"hello": "World"}}}},
        {"run": "show", "args": ["{work}/copied.txt"], "files": {"copied.txt": "in.txt"},
         "expect": {"stdout": {"file": "in.txt"}, "files": {"copied.txt": {"exact": "fixture text\n"}}}},
    ])
    assert outcome.result == "pass"
    assert (scratch / "work" / "kept" / "out.json").is_file()


def test_an_expected_file_that_is_missing_fails(run):
    outcome, _ = run(steps=[step(expect={"files": {"nope.txt": {"exact": ""}}})])
    assert outcome == runner.Outcome("fail", 1, "file nope.txt: missing")


def test_a_program_that_never_exits_is_stopped_at_the_time_limit(run):
    started = time.monotonic()
    outcome, _ = run(steps=[{"run": "slow", "timeout": 0.5}])
    assert outcome == runner.Outcome("fail", 1, "timed out")
    assert time.monotonic() - started < 5


def test_child_processes_left_behind_are_killed(run):
    # The child appends to `beat` in a loop; once the step is over the file must stop growing.
    outcome, scratch = run(steps=[{"run": "fork", "expect": {"stdout": {"exact": "done\n"}}}])
    assert outcome.result == "pass"
    beat = scratch / "work" / "beat"
    time.sleep(0.3)
    size = beat.stat().st_size if beat.exists() else 0
    time.sleep(0.5)
    assert (beat.stat().st_size if beat.exists() else 0) == size, "the child process is still running"


def test_endless_output_is_stopped(run, monkeypatch):
    monkeypatch.setattr(runner, "OUTPUT_LIMIT", 1000)
    started = time.monotonic()
    outcome, _ = run(steps=[{"run": "flood", "timeout": 20}])
    assert outcome == runner.Outcome("fail", 1, "output too large")
    assert time.monotonic() - started < 10


def test_a_missing_entry_point_fails(run, project):
    (project.build / "bin" / "greet").unlink()
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "entry point greet is missing or not executable")


def test_an_entry_point_that_cannot_be_started_fails(run, project):
    (project.build / "bin" / "greet").write_text("not a program")
    outcome, _ = run()
    assert outcome == runner.Outcome("fail", 1, "entry point greet could not be started")


def test_a_harness_fault_is_an_error(run, monkeypatch):
    monkeypatch.setattr(runner.recorder.Broker, "install", lambda *a: 1 / 0)
    outcome, _ = run()
    assert outcome.result == "error" and outcome.reason.startswith("harness: ZeroDivisionError")


@pytest.fixture
def shell(project, write_exec):
    """`greet` runs its first argument as a shell command."""
    write_exec(project.build / "bin" / "greet", '#!/bin/sh\nsh -c "$1"\n')
    signal.signal(signal.SIGALRM, lambda *_: pytest.fail("the harness blocked"))
    signal.alarm(20)
    yield
    signal.alarm(0)


def sh(command, **over):
    return {"run": "greet", "args": [command]} | over


@pytest.mark.parametrize("command", [
    "ln -s {fixture} out.txt",                     # a link to the very file expected
    "mkfifo out.txt",
    "mkdir out.txt",
])
def test_an_expected_file_must_be_a_regular_file(run, project, shell, command):
    fixture = project.holdouts / "fixtures" / "in.txt"
    outcome, _ = run(steps=[sh(command.format(fixture=fixture), expect={"files": {"out.txt": {"file": "in.txt"}}})])
    assert outcome == runner.Outcome("fail", 1, "file out.txt: is not a regular file")


def test_an_expected_file_is_not_reached_through_a_linked_folder(run, project, shell):
    fixtures = project.holdouts / "fixtures"
    outcome, _ = run(steps=[sh(f"ln -s {fixtures} d", expect={"files": {"d/in.txt": {"file": "in.txt"}}})])
    assert outcome == runner.Outcome("fail", 1, "file d/in.txt: is not a regular file")


def test_saving_output_replaces_a_fifo_the_program_left(run, shell):
    outcome, scratch = run(steps=[
        sh("mkfifo kept.txt", expect={"exit": 0}),
        sh("echo hi", save_stdout="kept.txt", expect={"exit": 0}),
        {"run": "show", "args": ["kept.txt"], "expect": {"stdout": {"exact": "hi\n"}}},
    ])
    assert outcome.result == "pass"


def test_harness_writes_do_not_follow_links_the_program_left(run, shell, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a").write_text("keep\n")
    (outside / "b").write_text("keep\n")
    outcome, scratch = run(steps=[
        sh(f"ln -s {outside}/a a.txt && ln -s {outside} d", expect={"exit": 0}),
        sh("echo hi", save_stdout="a.txt", files={"d/b": "in.txt"},
           expect={"files": {"a.txt": {"exact": "hi\n"}, "d/b": {"exact": "fixture text\n"}}}),
    ])
    assert outcome.result == "pass"
    assert (outside / "a").read_text() == (outside / "b").read_text() == "keep\n"


def test_a_fifo_where_the_next_step_output_goes_does_not_block(run, shell):
    outcome, _ = run(steps=[sh("mkfifo ../stdout-2 ../stderr-2", expect={"exit": 0}),
                            sh("echo hi", expect={"stdout": {"exact": "hi\n"}})])
    assert outcome.result == "pass"


def test_a_twin_that_hangs_past_the_step_time_limit_is_an_error(run):
    outcome, _ = run(steps=[step(args=["hang"], timeout=3)])
    assert outcome == runner.Outcome("error", 1, "twin names did not finish")


def test_a_twin_call_the_program_gave_up_on_is_not_an_error(run, shell):
    # A program may stop waiting for a slow twin and kill it; that is the program's choice, and the call still counts.
    give_up = sh('"$NAMES_CMD" hang </dev/null & sleep 3; kill -9 $!; echo ok', env={"NAMES_CMD": "{twin:names}"},
                 expect={"stdout": {"exact": "ok\n"}, "twin_calls": {"names": [{"args": ["hang"]}]}})
    outcome, _ = run(steps=[give_up])
    assert outcome == runner.Outcome("pass")


def test_a_call_given_up_on_earlier_is_not_blamed_for_a_later_time_limit(run, shell):
    give_up = sh('"$NAMES_CMD" hang </dev/null & sleep 3; kill -9 $!; echo ok', env={"NAMES_CMD": "{twin:names}"},
                 expect={"stdout": {"exact": "ok\n"}})
    outcome, _ = run(steps=[give_up, sh("sleep 5", timeout=1, expect={"exit": 0})])
    assert outcome == runner.Outcome("fail", 2, "timed out")


def test_a_step_gets_a_temporary_folder_it_can_write(run, project, write_exec):
    write_exec(project.build / "bin" / "greet", '#!/bin/sh\ntouch "$TMPDIR/x" && printf \'{"hello": "World"}\\n\'\n')
    outcome, scratch = run()
    assert outcome == runner.Outcome("pass") and (scratch / "work" / "x").exists()


def test_asking_for_a_seal_this_kernel_cannot_give_is_an_error_and_never_an_unsealed_run(run, project):
    from airlock_harness import sealed
    if sealed.available():
        pytest.skip("this machine has Landlock")
    hold = project.load()
    outcome = runner.run_scenario(project.scenario(), hold, project.build, project.build.parent / "scratch-sealed", seal=True)
    assert outcome.result == "error" and "seal" in outcome.reason


def test_a_program_that_kills_its_twin_is_an_error_never_a_pass(run, shell):
    # Landlock does not stop a sealed program signalling (check 1). The twin is the harness's child, as `greet` is;
    # the pattern's [s] keeps pgrep off this shell.
    kill = sh('"$NAMES_CMD" hang </dev/null & sleep 3; harness=$(ps -o ppid= -p $PPID); '
              'kill -s KILL -- -$(pgrep -P $harness -f "twins/name[s] hang"); wait; echo ok',   # dash: not -9 --
              env={"NAMES_CMD": "{twin:names}"}, expect={"stdout": {"exact": "ok\n"}})
    outcome, _ = run(steps=[kill])
    assert outcome == runner.Outcome("error", 1, "twin names failed")


def test_the_brokers_socket_is_a_path_in_a_folder_the_sealed_program_may_read(run, monkeypatch):
    # Landlock refuses a sealed program its parent's abstract sockets (check 1), so the broker listens on a path.
    import ast
    from pathlib import Path
    seen = []
    command = runner.sealed.command
    monkeypatch.setattr(runner.sealed, "command", lambda program, **kw: seen.append(kw) or command(program, **kw))
    outcome, scratch = run()
    config = ast.literal_eval((scratch / "twins" / ".names.py").read_text().splitlines()[0].removeprefix("CONFIG = "))
    assert outcome == runner.Outcome("pass") and seen
    assert any(Path(config["address"]).is_relative_to(folder) for folder in seen[0]["read"])


def test_a_twin_does_not_write_through_a_link_the_program_planted(run, project, write_exec, tmp_path):
    """Twins run unsealed. A twin that writes a relative path must not follow a link the program left for it."""
    target = tmp_path / "outside"
    target.write_text("untouched\n")
    write_exec(project.holdouts / "twins" / "names", "#!/bin/sh\necho called >> log\necho World\n")
    write_exec(project.build / "bin" / "greet", '#!/bin/sh\nln -s "$TARGET" log\nname=$("$NAMES_CMD" "$1")\n'
                                                'printf \'{"hello": "%s"}\\n\' "$name"\n')
    outcome, _ = run(steps=[step(env={"NAMES_CMD": "{twin:names}", "TARGET": str(target)},
                                 expect={"exit": 0, "stdout": {"json": {"hello": "World"}}})])
    assert outcome == runner.Outcome("pass") and target.read_text() == "untouched\n"


def test_a_call_from_a_process_the_program_detached_is_refused_counted_and_changes_nothing(run, shell):
    # The daemon is no longer the program's descendant when it calls, as a process left by an earlier step never is.
    detach = sh('( (sleep 1; "$NAMES_CMD" anyone </dev/null >/dev/null) & ); sleep 3; echo ok',
                env={"NAMES_CMD": "{twin:names}"}, expect={"stdout": {"exact": "ok\n"}, "twin_calls": {"names": []}})
    outcome, _ = run(steps=[detach])
    assert outcome == runner.Outcome("pass", refused_calls=1)


def test_a_step_whose_callers_the_harness_cannot_check_is_an_error(run, monkeypatch):
    # /proc hidden or unreadable: the program's own call is refused, and the step is never judged on that.
    def unreadable(pid):
        raise PermissionError(13, "hidden")

    monkeypatch.setattr(runner.recorder, "_parent", unreadable)
    outcome, _ = run()
    assert outcome == runner.Outcome("error", 1, runner.CALLER_UNCHECKED, refused_calls=1)


@pytest.mark.parametrize("over", [{}, {"run": "slow", "timeout": 1}], ids=["ends", "timed-out"])
def test_the_broker_forgets_the_program_before_anything_reaps_it(run, monkeypatch, over):
    """While the broker can be asked about the program, its pid must be the program's: the step's end comes first,
    the reaping after, whether the program ended or was stopped at the time limit."""
    seen = []
    end_step = runner.recorder.Broker.end_step

    def checked(self):
        if isinstance(self._program, runner.recorder._Program):
            try:
                os.waitid(os.P_PID, self._program.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                seen.append("unreaped")
            except ChildProcessError:
                seen.append("reaped")
        end_step(self)

    monkeypatch.setattr(runner.recorder.Broker, "end_step", checked)
    outcome, _ = run(steps=[step(**over)])
    assert seen == ["unreaped"] and outcome.result == ("fail" if over else "pass")


# A checker that holds when its input is a JSON greeting, written in shell: grep's answer is its own exit status.
GREETED = '#!/bin/sh\ngrep -q \'"hello"\'\n'


@pytest.fixture
def checked(project, write_exec, tmp_path):
    """Runs a scenario whose holdouts list the checkers given as name: body."""
    counter = iter(range(1000))

    def go(bodies, **over):
        for name, body in bodies.items():
            write_exec(project.holdouts / "checkers" / name, body)
        project.manifest(checkers={name: f"checkers/{name}" for name in bodies})
        scratch = tmp_path / f"checked-{next(counter)}"
        return runner.run_scenario(project.scenario(**over), project.load(), project.build, scratch), scratch

    return go


def test_a_checker_that_holds_passes_the_scenario(checked):
    outcome, _ = checked({"greeted": GREETED}, steps=[step(expect={"stdout": {"check": "greeted"}})])
    assert outcome == runner.Outcome("pass")


@pytest.mark.parametrize("where, expect, said", [
    ("stdout", {"stdout": {"check": "no"}}, "stdout"),
    ("stderr", {"stderr": {"check": "no"}}, "stderr"),
    ("file", {"files": {"out.json": {"check": "no"}}}, "file out.json"),
])
def test_a_checker_that_says_no_fails_the_scenario_with_the_fixed_reason(checked, where, expect, said):
    outcome, _ = checked({"no": "#!/bin/sh\necho PLANTED\nexit 1\n"},
                         steps=[step(save_stdout="out.json", expect=expect)])
    assert outcome == runner.Outcome("fail", 1, f"{said}: checker no said no")


@pytest.mark.parametrize("body, why", [
    ("#!/bin/sh\nexit 3\n", "failed (exit status 3)"),
    ("#!/bin/sh\nkill -9 $$\n", "failed (signal 9)"),
    ("not a program\n", "could not be started"),
])
def test_a_checker_error_is_an_error_never_a_pass(checked, body, why):
    outcome, _ = checked({"broken": body}, steps=[step(expect={"stdout": {"check": "broken"}})])
    assert outcome == runner.Outcome("error", 1, f"stdout: checker broken {why}")


def test_a_checker_past_its_time_limit_is_an_error(checked, monkeypatch):
    monkeypatch.setattr(runner.checkers, "TIMEOUT", 0.3)
    outcome, _ = checked({"slow": "#!/bin/sh\nsleep 30\n"}, steps=[step(expect={"stdout": {"check": "slow"}})])
    assert outcome == runner.Outcome("error", 1, "stdout: checker slow timed out")


def test_a_checker_runs_only_when_every_earlier_match_held(checked, tmp_path):
    ran = tmp_path / "ran"
    body = f"#!/bin/sh\ntouch {ran}\nexit 0\n"
    outcome, _ = checked({"mark": body}, steps=[step(expect={"exit": 9, "stdout": {"check": "mark"}})])
    assert outcome == runner.Outcome("fail", 1, "exit status 0, expected 9") and not ran.exists()
    outcome, _ = checked({"mark": body}, steps=[step(expect={"stdout": {"exact": "no"}, "stderr": {"check": "mark"}})])
    assert outcome.result == "fail" and not ran.exists()
    outcome, _ = checked({"mark": body}, steps=[step(expect={"stdout": {"check": "mark"}, "files": {"gone": {"exact": ""}}})])
    assert outcome == runner.Outcome("fail", 1, "file gone: missing") and ran.exists()


def test_a_checker_after_a_failed_step_never_runs(checked, tmp_path):
    ran = tmp_path / "ran"
    outcome, _ = checked({"mark": f"#!/bin/sh\ntouch {ran}\n"},
                         steps=[step(expect={"exit": 9}), step(expect={"stdout": {"check": "mark"}})])
    assert outcome.step == 1 and not ran.exists()


def test_a_file_is_judged_as_the_other_matches_read_it_and_one_too_large_never_reaches_the_checker(
        checked, monkeypatch, tmp_path, project, write_exec):
    ran = tmp_path / "ran"
    write_exec(project.build / "bin" / "show", '#!/bin/sh\nln -s /etc/hosts linked\nhead -c 2000 /dev/zero > big\n')
    body = f"#!/bin/sh\ntouch {ran}\n"
    outcome, _ = checked({"mark": body}, steps=[{"run": "show", "expect": {"files": {"linked": {"check": "mark"}}}}])
    assert outcome == runner.Outcome("fail", 1, "file linked: is not a regular file") and not ran.exists()
    monkeypatch.setattr(runner, "OUTPUT_LIMIT", 1000)
    outcome, _ = checked({"mark": body}, steps=[{"run": "show", "expect": {"files": {"big": {"check": "mark"}}}}])
    assert outcome == runner.Outcome("fail", 1, "file big: too large") and not ran.exists()


def test_a_checker_reads_its_own_hidden_files_and_its_folder_is_gone_after(checked, project):
    (project.holdouts / "fixtures" / "want.txt").write_text("World")
    outcome, scratch = checked({"named": '#!/bin/sh\ngrep -q "$(cat "$(dirname "$0")/../fixtures/want.txt")"\n'},
                               steps=[step(expect={"stdout": {"check": "named"}})])
    assert outcome == runner.Outcome("pass")
    assert sorted(path.name for path in scratch.iterdir()) == ["stderr-1", "stdout-1", "twins", "work"]


@pytest.mark.skipif(not runner.sealed.available(), reason="needs Landlock ABI 6, which this kernel lacks")
def test_a_sealed_checker_cannot_write_into_the_programs_working_folder(project, write_exec, tmp_path):
    write_exec(project.holdouts / "checkers" / "plant", '#!/bin/sh\necho planted > "$PWD/../work/planted"\nexit 0\n')
    project.manifest(checkers={"plant": "checkers/plant"})
    scenario = project.scenario(steps=[step(expect={"stdout": {"check": "plant"}}),
                                       {"run": "show", "args": ["planted"], "expect": {"exit": 1}}])
    outcome = runner.run_scenario(scenario, project.load(), project.build, tmp_path / "s", seal=True)
    assert outcome == runner.Outcome("pass")


@pytest.mark.skipif(not runner.sealed.available(), reason="needs Landlock ABI 6, which this kernel lacks")
def test_a_sealed_checker_cannot_read_the_built_folder(project, write_exec, tmp_path):
    write_exec(project.holdouts / "checkers" / "peek", f"#!/bin/sh\nls {project.build.resolve()} >/dev/null 2>&1 && exit 4\nexit 0\n")
    project.manifest(checkers={"peek": "checkers/peek"})
    scenario = project.scenario(steps=[step(expect={"stdout": {"check": "peek"}})])
    outcome = runner.run_scenario(scenario, project.load(), project.build, tmp_path / "s", seal=True)
    assert outcome == runner.Outcome("pass")
