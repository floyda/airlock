"""A worker sandbox that is held open: run several commands in it, take its commits out, then close it."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
import uuid
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import guard, openshell, paths, transfer
from .openshell import SandboxError, SandboxTimeout

PID_FILE = "/tmp/airlock-run.pid"
REPO = "/sandbox/repo"
BEAT = "/tmp/airlock-beat"      # touched by the engine while it is alive and watching
STALE = "/tmp/airlock-stale"    # left by the supervisor when it ended the worker for want of a heartbeat
STALE_AFTER_S = 120
# Claude Code needs a home folder it can write; the image's own is read-only. A command starts with a fresh beat
# (the supervisor cannot end it for a beat that is old) and with the stale marker cleared (stale() speaks of this
# command only).
READER = "/sandbox"                # a reader has no repository: it works in the sandbox's own folder
ANSWERS = "/sandbox/answers"        # where a reader writes its answers, one file a case
ANSWER_FORMAT = "/sandbox/answer.schema.json"
DISAGREEMENTS = "/sandbox/disagreements"   # the explainer's: one file for each case that did not agree
EXPLANATION = "/sandbox/explanation.md"     # where the explainer writes its report
CHANGE = "/sandbox/change"                  # the checker's: the change to the spec, a unified diff in small parts
FORMAT_CHANGE = "/sandbox/format-change"    # the checker's: the change to the answer format, when it has changed
EVIDENCE = "/sandbox/evidence"              # the drafter's: what keeps happening on a lane, and what its workers said
DRAFT = "/sandbox/lessons-draft.md"         # where the drafter writes the lessons it suggests
TICKET = "/sandbox/ticket.md"               # the reviewer's: the ticket the change was written for
REVIEW = "/sandbox/review.json"             # where the reviewer writes its findings
CASE_FORMAT = "/sandbox/case.schema.json"   # the case writer's: the shape of one case
WANTED = "/sandbox/wanted.json"             # the case writer's: the criteria that need cases, and how many
NEW_CASES = "/sandbox/new"                  # where the case writer writes its cases, one file each
WRITTEN_CASES = "/sandbox/written.jsonl"    # where it says which criteria each case tries, one line each
TOUCHED = "/sandbox/touched.json"           # where the checker writes the ids of the cases the change could alter


def _run(folder: str) -> str:
    return (f'mkdir -p /tmp/home && export HOME=/tmp/home && cd {folder} && touch {BEAT} && rm -f {STALE} '
            f'&& echo $$ > {PID_FILE} && exec "$@"')


RUN = _run(REPO)
# A sandbox refuses a signal to a process group, so a command's tree is ended one process at a time.
TREE = ('tree() { case $1 in ""|0|*[!0-9]*) return;; esac; kill -STOP "$1" 2>/dev/null; for c in $(pgrep -P "$1"); do tree "$c"; done; '
        'kill -KILL "$1" 2>/dev/null; }')
STOP = f'p=$(cat {PID_FILE} 2>/dev/null) || exit 0; {TREE}; tree "$p"; rm -f {PID_FILE}; exit 0'
# The supervisor. $1 is the heartbeat file and $2 the seconds it may go untouched. It ends the running command's
# tree and every Claude Code process, and goes on doing so until a heartbeat comes. It runs as the worker's own
# user, so a worker that means harm can kill it: it guards against a dead or sleeping engine, not a hostile worker.
WATCH = (f'{TREE}; while :; do sleep 5; now=$(date +%s); beat=$(stat -c %Y "$1" 2>/dev/null || echo 0); '
         f'[ $((now - beat)) -le "$2" ] && continue; : > {STALE}; '
         f'p=$(cat {PID_FILE} 2>/dev/null) && tree "$p"; rm -f {PID_FILE}; pkill -KILL -x claude; pkill -KILL -x claude.exe; done')
SUPERVISOR = "/tmp/airlock-supervisor.pid"
SUPERVISE = 'touch "$1" && (nohup sh -c "$3" sh "$1" "$2" >/dev/null 2>&1 & echo $! > "$4")'
# $1 the heartbeat file, $2 the supervisor's pid file. Exits SUPERVISOR_GONE when no process has that pid. The
# worker can write the pid file, so this sees a supervisor that was killed, not one that was replaced.
SUPERVISOR_GONE = 3
BEATING = (f'touch "$1" || exit 1; p=$(cat "$2" 2>/dev/null); case $p in ""|*[!0-9]*) exit {SUPERVISOR_GONE};; esac; '
           f'kill -0 "$p" 2>/dev/null || exit {SUPERVISOR_GONE}')


def beat_command() -> str:
    """The command a beat runs, as a log of exec calls shows it."""
    return " ".join(["sh", "-c", BEATING, "sh", BEAT, SUPERVISOR])
BUNDLE = "/tmp/airlock-repo.bundle"
# $1 the bundle, $2 its branch, $3 and $4 the name and email the worker commits with. The clone keeps no remote.
CLONE = ('git clone -q -b "$2" "$1" /sandbox/repo && rm -f "$1" && cd /sandbox/repo && git remote remove origin '
         '&& git config user.name "$3" && git config user.email "$4"')
# The worker's commits as one bundle, made in the sandbox with the sandbox's git. $1 a folder to make (named by the
# host; it must not exist yet), $2 the repo, $3 the commit the host handed over. The bundle names HEAD alone and
# leaves out all that $3 reaches, which the host has: a fetch of HEAD from it needs nothing else. Prints "none"
# when HEAD brings nothing beyond $3, "made" when the bundle is written, and nothing when either step fails.
BUNDLE_OUT = ('mkdir "$1" && cd "$2" && n=$(git rev-list --count "$3..HEAD" --) && '
              'if [ "$n" = 0 ]; then echo none; else git bundle create -q "$1/repo.bundle" HEAD "^$3" && echo made; fi')
# What a stopped worker had not committed, as one commit on top of its own. $1 the repo, $2 the message. The locks a git
# ended half way leaves behind would refuse every later one: nothing of the worker is running when this is. Files the
# project ignores are left out, a file that cannot be read keeps none of the others back, and no hook is run. Prints
# "made", or "none" when there was nothing to commit.
COMMIT_REST = (
    'cd "$1" && d=$(git rev-parse --absolute-git-dir) || exit 1; '
    'find "$d" \\( -name index.lock -o -name HEAD.lock -o -path "*/refs/*.lock" \\) -delete 2>/dev/null; '
    'g() { git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c commit.gpgSign=false "$@"; }; '
    'g add -A --ignore-errors >/dev/null 2>&1; '
    'if g diff --cached --quiet; then echo none; else g commit -q --no-verify -m "$2" >/dev/null 2>&1 && echo made; fi')
UNFINISHED = "Unfinished work"   # that commit's message
BUNDLE_MB = 200   # the most a worker's commits may come to, as a bundle; more is the worker's doing
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass(frozen=True)
class Credential:
    kind: str    # "subscription" or "api_key"
    secret: str


@dataclass(frozen=True)
class Ran:
    exit_code: int | None        # None when the command was ended at its time limit
    stdout: bytes                # redacted; empty when the lines went to on_line
    stderr: bytes                # redacted
    timed_out: bool = False
    secret_seen: bool = False    # the secret was in the output before it was redacted


class WorkerSession:
    """One worker sandbox. The secret never enters it; output and the repo are checked for it all the same."""

    def __init__(self, name: str, stack: ExitStack, secret: str, folder: str = REPO) -> None:
        self.name = name
        self._folder = folder   # where its commands run: the repository, or a reader's /sandbox
        self._stack = stack
        self._secret = secret
        self._lock = threading.Lock()
        self._running: subprocess.Popen[bytes] | None = None   # the local openshell process of run(), while it runs

    def _started(self, proc: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._running = proc

    def __enter__(self) -> WorkerSession:
        return self

    def __exit__(self, *exc_info: object) -> bool | None:
        # An error leaving the block passes through the sandbox, which adds why it was not Ready.
        try:
            return self._stack.__exit__(*exc_info)
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None

    def _holds(self, data: bytes) -> bool:
        return bool(self._secret) and self._secret.encode() in data

    def run(self, command: list[str], *, timeout: int = 3600,
            on_line: Callable[[bytes], None] | None = None) -> Ran:
        """Run a command in the repo (a reader's: in /sandbox). With on_line, each line of its output is handed over
        as it arrives."""
        argv = ["sh", "-c", _run(self._folder), "sh", *command]
        seen = False

        def redacted(line: bytes) -> None:
            nonlocal seen
            seen = seen or self._holds(line)
            on_line(guard.redact(line, self._secret))

        try:
            try:
                if on_line is None:
                    proc = openshell.exec(self.name, argv, timeout=timeout, on_start=self._started)
                else:
                    proc = openshell.stream(self.name, argv, on_line=redacted, timeout=timeout, on_start=self._started)
            finally:
                with self._lock:
                    self._running = None
        except SandboxTimeout as exc:
            self._end_command()
            seen = seen or self._holds(exc.stdout) or self._holds(exc.stderr)
            return Ran(None, guard.redact(exc.stdout, self._secret), guard.redact(exc.stderr, self._secret),
                       timed_out=True, secret_seen=seen)
        except BaseException as exc:
            # The sandbox is reused, so a command must not outlive the call that started it.
            self._end_command()
            if isinstance(exc, SandboxError):
                raise guard.without(exc, self._secret) from None
            raise
        seen = seen or self._holds(proc.stdout) or self._holds(proc.stderr)
        return Ran(proc.returncode, guard.redact(proc.stdout, self._secret), guard.redact(proc.stderr, self._secret),
                   secret_seen=seen)

    def redact(self, data: bytes) -> bytes:
        """The data with the secret gone. Lines are redacted as they arrive; text decoded from them may need it again."""
        return guard.redact(data, self._secret)

    def end(self, timeout: int = 10) -> None:
        """End the command this session is running, now, from any thread: its local openshell process is ended, so
        a run() in progress returns at once, and the command's tree in the sandbox is ended by the STOP script,
        given timeout seconds. Never raises; harmless with nothing running, twice, or on a sandbox that is gone."""
        with self._lock:
            running = self._running
        if running is not None:
            try:
                running.kill()
            except OSError:
                pass   # it had ended already
        try:
            openshell.exec(self.name, ["sh", "-c", STOP], timeout=timeout)
        except Exception:
            pass   # the sandbox is gone, or cannot be reached: nothing more to end here

    def _end_command(self) -> None:
        try:
            openshell.exec(self.name, ["sh", "-c", STOP], timeout=60)
        except SandboxError:
            pass  # the sandbox is gone; the caller finds that out from state()

    def pull_repo(self, dest: Path) -> str | None:
        """Copy /sandbox/repo to dest. Returns why it was withheld, or None when it was delivered.

        Not on the engine's path, and not hardened as pull_commits is: the whole tree comes out as an archive,
        with no limit on its size, and is unpacked on the host (by the data filter). Only `airlock-sandbox worker`
        uses it."""
        if dest.exists():
            raise ValueError(f"{dest} already exists")
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "repo"
            try:
                transfer.pull_dir(self.name, REPO, stage)
            except SandboxError as exc:
                raise guard.without(exc, self._secret) from None
            withheld = guard.scan_repo(stage, self._secret) if self._secret else None
            if withheld is None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(stage, dest)
        return withheld

    def commit_rest(self, *, timeout: int = 60) -> bool:
        """Commit what the worker left uncommitted, in the sandbox and with its git, as one commit named UNFINISHED.
        For a worker that has been ended: its git's locks are cleared. Returns whether there is such a commit; a
        SandboxError when the sandbox does not answer or git would not."""
        try:
            ran = openshell.exec(self.name, ["sh", "-c", COMMIT_REST, "sh", REPO, UNFINISHED], timeout=timeout)
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None
        said = ran.stdout.strip() if ran.returncode == 0 else b""
        if said not in (b"made", b"none"):
            raise SandboxError(f"what the worker had not committed could not be committed in sandbox {self.name}")
        return said == b"made"

    def pull_commits(self, dest: Path, base: str, *, timeout: int = 600) -> str | None:
        """Take what the repo's HEAD brings beyond base out of the sandbox as one git bundle, at dest. Returns why
        it was refused (the worker's doing), or None; dest then holds the bundle, or does not exist when HEAD
        brings nothing new. A sandbox that is no longer Ready is a SandboxError.

        Only that one file comes out, through a byte limit (BUNDLE_MB). Nothing in it is opened here: the caller
        fetches from it into a repository of its own, and checks it with scan(). The working tree, the worker's
        .git and its settings stay behind."""
        if dest.exists():
            raise ValueError(f"{dest} already exists")
        if not COMMIT.fullmatch(base):
            raise ValueError(f"not a commit id: {base!r}")
        folder = f"/sandbox/.airlock-out-{uuid.uuid4().hex[:8]}"

        def whose(why: str) -> str:
            """A step failed. While the sandbox is Ready, only the worker can have caused it."""
            if openshell.ready(self.name):
                return why
            raise SandboxError(f"{why}: sandbox {self.name} is no longer Ready "
                               f"({openshell.state_note(self.name) or 'state unknown'})")

        try:
            try:
                made = openshell.exec(self.name, ["sh", "-c", BUNDLE_OUT, "sh", folder, REPO, base], timeout=timeout)
            except SandboxError:
                return whose("the worker's commits could not be bundled")
            said = made.stdout.strip() if made.returncode == 0 else b""
            if said == b"none":
                return None
            if said != b"made":
                return whose("the worker's commits could not be bundled")
            try:
                transfer.pull_capped(self.name, f"{folder}/repo.bundle", dest, limit=int(BUNDLE_MB * 1024 * 1024),
                                     timeout=timeout)
            except openshell.OverLimit:
                return f"the worker's commits come to more than {BUNDLE_MB} MB"
            except SandboxError:
                return whose("the worker's commits could not be taken out of the sandbox")
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None
        return None

    def pull_capped(self, remote: str, dest: Path, *, limit: int) -> None:
        """One regular file from the sandbox, through the byte limit (transfer.pull_capped): openshell.OverLimit
        when it is larger, a SandboxError when it is not one regular file. Nothing is unpacked or opened here."""
        try:
            transfer.pull_capped(self.name, remote, dest, limit=limit)
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None

    def scan(self, clone: Path, before: str, after: str) -> str | None:
        """Why the commits after brings beyond before, once fetched into the host's own clone, must not leave the
        host: the credential is in one of their objects. None when it is not, or when there is no credential."""
        return guard.scan_commits(clone, before, after, self._secret) if self._secret else None

    def state(self) -> str:
        """Why the sandbox is not Ready, or "" when it is Ready or cannot be asked."""
        return openshell.state_note(self.name)

    def beat(self) -> bool:
        """Tell the supervisor in the sandbox that the engine is still here. False when the supervisor is gone:
        killed, most likely by the worker, so nothing in the sandbox will end the worker if the engine dies. The
        engine counts that as the worker's misconduct (worker_crashed). A sandbox that cannot be reached raises."""
        try:
            proc = openshell.exec(self.name, ["sh", "-c", BEATING, "sh", BEAT, SUPERVISOR], timeout=20)
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None
        if proc.returncode == SUPERVISOR_GONE:
            return False
        if proc.returncode != 0:
            raise SandboxError(f"the heartbeat could not be written in sandbox {self.name}")
        return True

    def stale(self) -> bool:
        """Whether the supervisor ended the worker because no heartbeat came. False when it cannot be asked."""
        try:
            return openshell.exec(self.name, ["test", "-e", STALE], timeout=20).returncode == 0
        except SandboxError:
            return False

    def kill(self) -> None:
        """Delete the sandbox now, with whatever is running in it. Never raises; close() afterwards is harmless."""
        openshell.delete(self.name)

    def close(self) -> None:
        try:
            self._stack.close()
        except SandboxError as exc:
            raise guard.without(exc, self._secret) from None


def _opened(prefix: str, *, credential: Credential | None, image: str | None, on_start: Callable[[str], None] | None,
            stale_after: int, policy: str | None, fill: Callable[[str], None], folder: str) -> WorkerSession:
    """Start a sandbox with the worker policy (or `policy`'s text) and its supervisor, then `fill` it. Whatever goes
    wrong deletes it again, and no error carries the secret."""
    secret = credential.secret if credential is not None else ""
    providers: list[str] = []
    if credential is not None:
        # The provider holds the secret; the sandbox gets a placeholder. Without one there is no way out at all.
        provider, profile, env = paths.CREDENTIALS[credential.kind]
        openshell.provider(provider, profile=profile, credential={env: credential.secret})
        providers = [provider]
    stack = ExitStack()
    try:
        file = paths.POLICIES / "worker.yaml"
        if policy is not None:
            # The file is needed only while the sandbox is created; the folder goes when the session closes.
            file = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "worker.yaml"
            file.write_text(policy)
        # on_start hears the name before the sandbox exists: a kill during the boot leaves a name on record.
        name = stack.enter_context(openshell.sandbox(prefix, image=image or paths.base(), policy=file, providers=providers,
                                                     on_name=on_start))
        started = openshell.exec(name, ["sh", "-c", SUPERVISE, "sh", BEAT, str(stale_after), WATCH, SUPERVISOR],
                                 timeout=60)
        if started.returncode != 0:
            raise SandboxError(f"the supervisor could not be started in sandbox {name}")
        fill(name)
    except BaseException as exc:
        try:
            stack.__exit__(*sys.exc_info())
        except SandboxError as closing:
            raise guard.without(closing, secret) from None
        if isinstance(exc, SandboxError):
            raise guard.without(exc, secret) from None
        raise
    return WorkerSession(name, stack, secret, folder)


def _clone(name: str, bundle: Path, branch: str, identity: tuple[str, str]) -> None:
    """Put a branch, handed over as a git bundle, in the sandbox as its repository."""
    transfer.push_file(name, bundle, BUNDLE)
    cloned = openshell.exec(name, ["sh", "-c", CLONE, "sh", BUNDLE, branch, *identity], timeout=300)
    if cloned.returncode != 0:
        raise SandboxError(f"the repo could not be cloned in sandbox {name}: "
                           f"{cloned.stderr.decode(errors='replace').strip()[-300:]}")


def open_worker(*, spec: Path, repo: Path | None = None, bundle: Path | None = None, branch: str | None = None,
                identity: tuple[str, str] | None = None, credential: Credential | None = None,
                image: str | None = None, on_start: Callable[[str], None] | None = None,
                stale_after: int = STALE_AFTER_S, policy: str | None = None) -> WorkerSession:
    """Start a worker sandbox holding one repo and its spec. The caller must close it, and must call beat()
    at least every stale_after seconds while a command runs, or the supervisor in the sandbox ends the command.

    The repo is either a folder on the host, uploaded as it is, or a git bundle, cloned inside the sandbox on
    `branch` with `identity` (a name and an email) to commit as. A bundle is how the engine hands over a branch:
    nothing a worker committed is then ever written out on the host. `policy` is a policy's text to create the
    sandbox with, in place of the worker policy file. `image` is the configured base image when none is given."""
    if (repo is None) == (bundle is None) or (bundle is not None and (branch is None or identity is None)):
        raise ValueError("give a repo folder, or a bundle with its branch and identity")

    def fill(name: str) -> None:
        if bundle is not None:
            _clone(name, bundle, branch, identity)
        else:
            transfer.push_dir(name, repo, "/sandbox/repo")
        transfer.push_dir(name, spec, "/sandbox/spec")

    return _opened("airlock-worker", credential=credential, image=image, on_start=on_start, stale_after=stale_after,
                   policy=policy, fill=fill, folder=REPO)


def open_reviewer(*, bundle: Path, branch: str, identity: tuple[str, str], spec: Path, ticket: Path,
                  credential: Credential | None = None, image: str | None = None,
                  on_start: Callable[[str], None] | None = None, stale_after: int = STALE_AFTER_S,
                  policy: str | None = None) -> WorkerSession:
    """Start a reviewer's sandbox: a branch and its history cloned as a worker's is, the spec at /sandbox/spec and the
    ticket at /sandbox/ticket.md. It writes /sandbox/review.json, and nothing it does to
    the repository is taken out. There is no hidden test and no worker's word. The worker's policy and supervisor."""

    def fill(name: str) -> None:
        _clone(name, bundle, branch, identity)
        transfer.push_dir(name, spec, "/sandbox/spec")
        transfer.push_file(name, ticket, TICKET)

    return _opened("airlock-review", credential=credential, image=image, on_start=on_start, stale_after=stale_after,
                   policy=policy, fill=fill, folder=REPO)


def open_reader(*, spec: Path, cases: Path, answer_format: Path, credential: Credential | None = None,
                image: str | None = None, on_start: Callable[[str], None] | None = None,
                stale_after: int = STALE_AFTER_S, policy: str | None = None) -> WorkerSession:
    """Start a reader's sandbox: the spec at /sandbox/spec, one chunk's case inputs at /sandbox/cases, the answer
    format at /sandbox/answer.schema.json, and an empty /sandbox/answers for the reader to write to. There is no
    repository, and nothing else: no hidden tests, no other reader's work. The worker's policy and supervisor."""

    def fill(name: str) -> None:
        transfer.push_dir(name, spec, "/sandbox/spec")
        transfer.push_dir(name, cases, "/sandbox/cases")
        transfer.push_file(name, answer_format, ANSWER_FORMAT)
        made = openshell.exec(name, ["mkdir", "-p", ANSWERS], timeout=60)
        if made.returncode != 0:
            raise SandboxError(f"the answers folder could not be made in sandbox {name}")

    return _opened("airlock-reader", credential=credential, image=image, on_start=on_start, stale_after=stale_after,
                   policy=policy, fill=fill, folder=READER)


def open_checker(*, spec: Path, cases: Path, change: Path, format_change: Path | None = None,
                 answer_format: Path | None = None, credential: Credential | None = None,
                 image: str | None = None, on_start: Callable[[str], None] | None = None,
                 stale_after: int = STALE_AFTER_S, policy: str | None = None) -> WorkerSession:
    """Start the checker's sandbox for a chunk agreed on an older spec: the new spec at /sandbox/spec, the chunk's
    case inputs at /sandbox/cases, and the change to the spec at /sandbox/change, a folder of its parts. When the answer
    format has changed too, its change is at /sandbox/format-change, in parts as well, and the format at
    /sandbox/answer.schema.json. It writes /sandbox/touched.json.
    There is no answer, no agreed result, no hidden test and no reader's sandbox. The worker's policy and supervisor."""

    def fill(name: str) -> None:
        transfer.push_dir(name, spec, "/sandbox/spec")
        transfer.push_dir(name, cases, "/sandbox/cases")
        transfer.push_dir(name, change, CHANGE)
        if format_change is not None:
            transfer.push_dir(name, format_change, FORMAT_CHANGE)
        if answer_format is not None:
            transfer.push_file(name, answer_format, ANSWER_FORMAT)

    return _opened("airlock-check", credential=credential, image=image, on_start=on_start,
                   stale_after=stale_after, policy=policy, fill=fill, folder=READER)


def open_writer(*, spec: Path, cases: Path, shape: Path, wanted: Path, credential: Credential | None = None,
                image: str | None = None, on_start: Callable[[str], None] | None = None,
                stale_after: int = STALE_AFTER_S, policy: str | None = None) -> WorkerSession:
    """Start the sandbox of an agreement lane's case writer: the spec at /sandbox/spec, the inputs of the cases that
    are there already at /sandbox/cases, a folder for each chunk, the shape of a case at /sandbox/case.schema.json,
    the criteria that need cases at /sandbox/wanted.json, and an empty /sandbox/new for the cases it writes. It also
    writes /sandbox/written.jsonl. There is no repository, no ticket, no answer, no hidden test and no reader's
    sandbox. The worker's policy and supervisor."""

    def fill(name: str) -> None:
        transfer.push_dir(name, spec, "/sandbox/spec")
        transfer.push_dir(name, cases, "/sandbox/cases")
        transfer.push_file(name, shape, CASE_FORMAT)
        transfer.push_file(name, wanted, WANTED)
        made = openshell.exec(name, ["mkdir", "-p", NEW_CASES], timeout=60)
        if made.returncode != 0:
            raise SandboxError(f"the folder for new cases could not be made in sandbox {name}")

    return _opened("airlock-cases", credential=credential, image=image, on_start=on_start,
                   stale_after=stale_after, policy=policy, fill=fill, folder=READER)


def open_explainer(*, spec: Path, disagreements: Path, answer_format: Path, credential: Credential | None = None,
                   image: str | None = None, on_start: Callable[[str], None] | None = None,
                   stale_after: int = STALE_AFTER_S, policy: str | None = None) -> WorkerSession:
    """Start the explainer's sandbox for a handed-back agreement run: the spec at /sandbox/spec, one file for each
    case that did not agree at /sandbox/disagreements, and the answer format at /sandbox/answer.schema.json. It writes
    /sandbox/explanation.md. There is no repository, no agreed case, no hidden test and no reader's sandbox. The
    worker's policy and supervisor."""

    def fill(name: str) -> None:
        transfer.push_dir(name, spec, "/sandbox/spec")
        transfer.push_dir(name, disagreements, DISAGREEMENTS)
        transfer.push_file(name, answer_format, ANSWER_FORMAT)

    return _opened("airlock-why", credential=credential, image=image, on_start=on_start,
                   stale_after=stale_after, policy=policy, fill=fill, folder=READER)


def open_drafter(*, evidence: Path, credential: Credential | None = None, image: str | None = None,
                 on_start: Callable[[str], None] | None = None, stale_after: int = STALE_AFTER_S,
                 policy: str | None = None) -> WorkerSession:
    """Start the sandbox of the drafter of lessons: the evidence folder at /sandbox/evidence and nothing else. It writes
    /sandbox/lessons-draft.md. There is no repository, no specification and no hidden test. The worker's policy and
    supervisor."""

    def fill(name: str) -> None:
        transfer.push_dir(name, evidence, EVIDENCE)

    return _opened("airlock-draft", credential=credential, image=image, on_start=on_start, stale_after=stale_after,
                   policy=policy, fill=fill, folder=READER)
