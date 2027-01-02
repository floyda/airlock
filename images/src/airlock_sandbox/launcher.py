"""Runs workers and validation inside sandboxes."""
from __future__ import annotations

import shutil
import json
import re
import tempfile
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import guard, image, layers, openshell, paths, session, transfer
from .openshell import SandboxError

# --seal: the harness refuses to run a program it cannot seal, rather than run it beside the hidden tests.
HARNESS = ["airlock-harness", "run", "--seal", "--holdouts", "/sandbox/holdouts", "--build", "/sandbox/built",
           "--out", "/sandbox/out/scorecard.json"]
MUTANTS = ("airlock-harness mutants --seal --holdouts /sandbox/holdouts --good /sandbox/built --seed {seed} "
           "> /sandbox/out/mutants.json")
# The hidden tests played to see which functions each one runs, in place of a judged run: what to play, and the owner's
# own tracer when there is one, which a sealed program may read and nothing else of ours beside it.
WANTED, TRACER = "/sandbox/wanted.json", "/sandbox/tracer/trace"
TRACE = ["airlock-harness", "trace", "--seal", "--holdouts", "/sandbox/holdouts", "--build", "/sandbox/built",
         "--wanted", WANTED, "--out", "/sandbox/out/trace.json"]
RESULT_FILES = ("scorecard.json", "mutants.json", "trace.json")
# Copy only the result files into a fresh folder, so that nothing else the test stage left behind is pulled out.
RESULTS = "/sandbox/results"
COLLECT = ('rm -rf "$1" && mkdir -p "$1" && for f in scorecard.json mutants.json trace.json; do '
           'if [ -f "/sandbox/out/$f" ]; then cp "/sandbox/out/$f" "$1/$f"; fi; done')
BUILD_BRANCH = "airlock-build"                       # the branch a commit's bundle names
SOURCE_BUNDLE = "/tmp/airlock-src.bundle"
BUILT_IN = "/tmp/airlock-built.tar"
# $1 the bundle, $2 its branch. The build sees the commit's files and no git data, as it always has.
CHECK_OUT = 'git clone -q -b "$2" "$1" /sandbox/src && rm -rf /sandbox/src/.git "$1"'
# $1 the built folder, $2 the most bytes to write. The archive goes into a folder made now, whose name the build
# could not know, and is written through head -c, so it is never more than $2 bytes however large or sparse the
# output. Prints the folder, tar's exit status and the archive's size in bytes.
PACK = ('d=$(mktemp -d /sandbox/.airlock-out-XXXXXXXX) && { tar -cf - -C "$1" . ; echo "$?" > "$d/status"; } '
        '| head -c "$2" > "$d/built.tar" && echo "$d $(cat "$d/status") $(stat -c %s "$d/built.tar")"')
PACKED = re.compile(r"(/sandbox/\.airlock-out-[A-Za-z0-9]{8}) ([0-9]+) ([0-9]+)")
HARNESS_PYTHON = "/opt/airlock/venv/bin/python"
# $1 the archive, $2 the most bytes one file may grow to, $3 a file for the sealed launcher's own status, $4 the
# folder to unpack into. The archive is the build's bytes, or a leftover process's: tar runs under the harness's
# own seal, which lets it read the archive and the system folders and write under $4 and nowhere else, so the
# kernel refuses a member that would land outside, through a link or as a hard link to a file outside. GNU tar's
# own defaults (leading / stripped, .. refused, links made last) and the options here are a second line. Prints
# the launcher's status, which is empty unless it failed: "s" it could not seal, "x" it could not start tar. Exits
# with tar's status, or 127 from the launcher.
UNPACK = ('mkdir -p "$4" || exit 1; ' + HARNESS_PYTHON + ' -I -m airlock_harness.sealed --seal --read "$1" '
          '--write "$4" --fsize "$2" --status-fd 3 -- /usr/bin/tar -xf "$1" -C "$4" '
          '--no-same-owner --no-same-permissions 3>"$3"; s=$?; cat "$3" 2>/dev/null; '
          '[ "$s" = 0 ] && rm -f "$1"; exit "$s"')
BUILT = "/sandbox/built"
UNPACK_STATUS = "/tmp/airlock-unpack-status"
BEAT_EVERY_S = 30   # the supervisor in a worker sandbox ends a command after 120 s without a beat
LOG_KEEP = 4 << 20  # the most of the build's output build.log holds: its first and its last 2 MB, around a [cut] line
HARNESS_LOG_KEEP = 1 << 20   # the most of the harness's standard error harness.log holds: the end of it


class BuildFailed(Exception):
    """The project's build command did not succeed. part names the input, in a joint validation."""

    def __init__(self, message: str, part: str | None = None) -> None:
        super().__init__(message)
        self.part = part


class NoResults(SandboxError):
    """The test stage ended without a result file that can be read. Its message can quote the harness,
    which ran beside the hidden tests, so it is for the operator only. kind says which fault it was:
    "seal_unavailable" (the harness would not run the program unsealed), "seal_unknown" (the image's harness
    is older than --seal), "trace_unknown" (it is older than `trace`) or "no_results" (anything else)."""

    def __init__(self, message: str, kind: str = "no_results") -> None:
        super().__init__(message)
        self.kind = kind


def _fault_kind(said: bytes) -> str:
    """Which fault the harness's standard error shows. Only fixed forms are matched: the harness's own line for a
    seal it could not make, and argparse's for an option it does not know."""
    lines = said.decode(errors="replace").splitlines()
    if any(line.startswith("airlock-harness: seal_unavailable:") for line in lines):
        return "seal_unavailable"
    if any(line.startswith("airlock-harness") and "unrecognized arguments:" in line and "--seal" in line.split()
           for line in lines):
        return "seal_unknown"
    if any(line.startswith("airlock-harness") and "invalid choice: 'trace'" in line for line in lines):
        return "trace_unknown"
    return "no_results"


@dataclass(frozen=True)
class WorkerResult:
    exit_code: int
    token_seen: bool
    withheld: str | None = None  # why the repo was not delivered, if it was not


def validate(*, build_cmd: str, built_dir: str, holdouts: Path, out: Path, source: Path | None = None,
             bundle: Path | None = None, branch: str = BUILD_BRANCH, image: str | None = None,
             label: str = "unlabelled", seed: int = 0, mutants: bool = False,
             on_start: Callable[[str, str], None] | None = None, test_limit: int = 3600, max_mb: int = 200,
             build_policy: str | None = None, build_limit: int = 1800, test_image: str | None = None,
             wanted: Path | None = None, tracer: Path | None = None) -> int:
    """Build in one sandbox, test in another. Returns the harness's exit status.

    With wanted, a file that says which hidden tests to play and which functions are asked about, the tests are traced
    in place of a judged run, and out/trace.json says what each one ran. tracer is the owner's own program for it.

    The source is a folder on the host, uploaded as it is, or a git bundle, cloned inside the build sandbox.
    The built folder goes from the build sandbox to the test sandbox as one archive that is never opened on
    the host. on_start(role, name) is called before each sandbox is created; role is "build" or "test".
    build_policy is the text of the policy the build sandbox is created with, in place of the validator's; the
    test sandbox's never changes. build_limit is the build command's time limit in seconds. image is the build
    sandbox's, the configured base image when none is given; the test sandbox starts from test_image when one is
    given.
    """
    image = image or paths.base()
    rel = PurePosixPath(built_dir)
    if not built_dir or rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"built_dir must be a relative path inside the source: {built_dir!r}")
    if (source is None) == (bundle is None):
        raise ValueError("give a source folder or a bundle, and not both")
    policy = paths.POLICIES / "validator.yaml"
    out.mkdir(parents=True, exist_ok=True)
    for name in (*RESULT_FILES, "build.log", "harness.log"):
        (out / name).unlink(missing_ok=True)
    log = out / "build.log"
    cap = max_mb * 1024 * 1024
    with tempfile.TemporaryDirectory() as tmp:
        build_file = policy
        if build_policy is not None:
            # A file only while the sandbox is created; it goes with the temporary folder.
            build_file = Path(tmp) / "build-policy.yaml"
            build_file.write_text(build_policy)
        built = _build(Path(tmp), key="one", image=image, policy=build_file, source=source, bundle=bundle,
                       branch=branch, build_cmd=build_cmd, built_dir=built_dir, max_mb=max_mb,
                       build_limit=build_limit, log=log, on_start=on_start)
        return _test([(built, BUILT, cap, None, log)], tmp=Path(tmp), image=test_image or image, policy=policy,
                     holdouts=holdouts, out=out, label=label, seed=seed, mutants=mutants, test_limit=test_limit,
                     on_start=on_start, wanted=wanted, tracer=tracer)


def _build(tmp: Path, *, key: str, image: str, policy: Path, source: Path | None, bundle: Path | None, branch: str,
           build_cmd: str, built_dir: str, max_mb: int, build_limit: int, log: Path,
           on_start: Callable[[str, str], None] | None, part: str | None = None) -> Path:
    """Build one source in a sandbox of its own and bring its built folder out as one archive, which is returned.
    The hidden tests are not there, so a hostile build has nothing to find. Every failure that is the work's own is
    a BuildFailed, with one line of ours added to the log."""
    cap = max_mb * 1024 * 1024
    built = tmp / f"built-{key}.tar"

    def failed(why: str, said: bytes = b"") -> BuildFailed:
        """The build's own output, then one line of ours saying why it counts as failed."""
        with open(log, "ab") as written:
            written.write(said + f"\n{why}\n".encode())
        return BuildFailed(why, part)

    def whose(sb: str, why: str) -> Exception:
        """A step on the build's output failed. While the sandbox is Ready, only the build can have caused it."""
        if openshell.ready(sb):
            return failed(why)
        return SandboxError(f"{why}: sandbox {sb} is no longer Ready ({openshell.state_note(sb) or 'state unknown'})")

    with openshell.sandbox("airlock-build", image=image, policy=policy,
                           on_name=(lambda name: on_start("build", name)) if on_start else None) as sb:
        if bundle is not None:
            transfer.push_file(sb, bundle, SOURCE_BUNDLE)
            cloned = openshell.exec(sb, ["sh", "-c", CHECK_OUT, "sh", SOURCE_BUNDLE, branch], timeout=600)
            if cloned.returncode != 0:
                # The work's own fault: a commit git cannot write out, even here.
                raise failed("the commit could not be checked out in the build sandbox", cloned.stdout + cloned.stderr)
        else:
            transfer.push_dir(sb, source, "/sandbox/src")
        # The build's output goes to the log as it comes, through a cap: its head and its tail are kept.
        try:
            with open(log, "wb") as written:
                proc = openshell.exec_log(sb, ["sh", "-c", f"cd /sandbox/src && {build_cmd}"], written,
                                          keep=LOG_KEEP, timeout=build_limit)
        except openshell.SandboxTimeout:
            raise failed("the build command timed out") from None
        if proc.returncode != 0:
            raise BuildFailed(f"the build command ended with exit status {proc.returncode}", part)
        if openshell.exec(sb, ["test", "-d", f"/sandbox/src/{built_dir}"]).returncode != 0:
            raise BuildFailed(f"the build left no folder at {built_dir}", part)
        # The cap is on the archive, in bytes, and holds inside the sandbox: nothing over it is taken out.
        try:
            packed = openshell.exec(sb, ["sh", "-c", PACK, "sh", f"/sandbox/src/{built_dir}", str(cap + 1)],
                                    timeout=600)
        except SandboxError:
            raise whose(sb, "the build output could not be packed") from None
        found = PACKED.fullmatch(packed.stdout.decode(errors="replace").strip())
        if packed.returncode != 0 or found is None:
            raise whose(sb, "the build output could not be packed")
        folder, status, size = found.group(1), found.group(2), int(found.group(3))
        if size > cap:
            raise failed(f"the build output is larger than {max_mb} MB")
        if status != "0":
            raise failed("the build output could not be packed")
        # A process the build left running may still change the file: the host takes no more than cap bytes.
        try:
            transfer.pull_capped(sb, f"{folder}/built.tar", built, limit=cap)
        except openshell.OverLimit:
            raise failed(f"the build output grew past {max_mb} MB while it was taken out") from None
        except SandboxError:
            raise whose(sb, "the build output could not be taken out of the build sandbox") from None
    if built.stat().st_size > cap:
        raise failed(f"the build output grew past {max_mb} MB while it was taken out")
    if built.stat().st_size != size:
        # Cut short on the way, or changed by a process the build left running: either way it is not what was packed.
        raise failed("the build output changed while it was taken out")
    return built


def _test(archives: Sequence[tuple[Path, str, int, str | None, Path]], *, tmp: Path, image: str, policy: Path,
          holdouts: Path, out: Path, label: str, seed: int, mutants: bool, test_limit: int,
          on_start: Callable[[str, str], None] | None, wanted: Path | None = None, tracer: Path | None = None) -> int:
    """Unpack each archive (its path, the folder it goes to, its size cap in bytes, the part it came from and that
    part's build log) in one fresh sandbox, under the harness's seal, then bring in the hidden tests and run them.
    Every archive is opened before the hidden tests arrive, so there is nothing of theirs for a member to land on."""
    pulled = tmp / "results"
    with openshell.sandbox("airlock-test", image=image, policy=policy,
                           on_name=(lambda name: on_start("test", name)) if on_start else None) as sb:
        for built, folder, cap, part, log in archives:
            # The script removes the archive after a clean unpack, so the next one can take its place.
            transfer.push_file(sb, built, BUILT_IN)
            unpacked = openshell.exec(sb, ["sh", "-c", UNPACK, "sh", BUILT_IN, str(cap), UNPACK_STATUS, folder],
                                      timeout=600)
            if unpacked.returncode != 0:
                if unpacked.stdout.strip() in (b"s", b"x"):
                    # The harness's launcher, not the build: it could not seal tar, or could not start it. The same
                    # fault the test stage reports, kept for the operator the same way.
                    (out / "harness.log").write_bytes(unpacked.stderr[-HARNESS_LOG_KEEP:])
                    kind = "seal_unavailable" if unpacked.stdout.strip() == b"s" else "no_results"
                    raise NoResults("the harness's launcher could not unpack the build output "
                                    f"({'it could not seal tar' if kind == 'seal_unavailable' else 'tar did not start'})",
                                    kind)
                why = "the build output could not be unpacked in the test sandbox"
                with open(log, "ab") as written:
                    written.write(f"\n{why}\n".encode())
                raise BuildFailed(why, part)
        transfer.push_dir(sb, holdouts, "/sandbox/holdouts")
        openshell.exec(sb, ["mkdir", "-p", "/sandbox/out"])
        if wanted is not None:
            transfer.push_file(sb, wanted, WANTED)
            if tracer is not None:
                transfer.push_file(sb, tracer, TRACER)
                openshell.exec(sb, ["chmod", "755", TRACER])
            argv = [*TRACE, *(["--tracer", TRACER] if tracer is not None else [])]
        else:
            argv = [*HARNESS, f"--build-label={label}", "--seed", str(seed)]
        runs = [openshell.exec(sb, argv, timeout=test_limit)]
        if mutants:
            runs.append(openshell.exec(sb, ["sh", "-c", MUTANTS.format(seed=seed)], timeout=3600))
        openshell.exec(sb, ["sh", "-c", COLLECT, "sh", RESULTS])
        transfer.pull_dir(sb, RESULTS, pulled)
    try:
        _keep_results(pulled, out, ["trace.json"] if wanted is not None
                      else ["scorecard.json", *(["mutants.json"] if mutants else [])])
    except SandboxError as exc:
        # The harness's own words are the only clue to why it wrote nothing. They are kept for the operator
        # beside the build log, through a cap, and never go to a worker: the harness ran beside the hidden tests.
        words = b"".join(run.stderr for run in runs)[-HARNESS_LOG_KEEP:]
        (out / "harness.log").write_bytes(words)
        said = [line for line in words.decode(errors="replace").splitlines() if line.strip()]
        raise NoResults(f"{exc}; the harness said: {said[-1].strip()[:300]}" if said else str(exc),
                        _fault_kind(words)) from None
    return max(run.returncode for run in runs)


# The hidden tests against the harness's own stub programs and the project's, with no build: nothing a worker wrote
# is in the sandbox. The report goes to a file of its own, then alone into a fresh folder to be pulled out.
STUBS = "airlock-harness stubs --seal --holdouts /sandbox/holdouts --seed 0 > /sandbox/out/stubs.json"
COLLECT_STUBS = ('rm -rf "$1" && mkdir -p "$1" && if [ -f /sandbox/out/stubs.json ]; then '
                 'cp /sandbox/out/stubs.json "$1/stubs.json"; fi')


def stubs(*, holdouts: Path, out: Path, image: str | None = None, test_limit: int = 3600,
          on_start: Callable[[str, str], None] | None = None) -> int:
    """Run `airlock-harness stubs` on the hidden tests in a fresh test sandbox with the validator's policy (no
    network). Writes out/stubs.json, the harness's report, once it is a JSON object. Returns the harness's exit
    status: 0 every scenario failed every stub it may not pass, 1 one did not, 2 the harness could not judge."""
    out.mkdir(parents=True, exist_ok=True)
    for name in ("stubs.json", "harness.log"):
        (out / name).unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        pulled = Path(tmp) / "results"
        with openshell.sandbox("airlock-test", image=image or paths.base(), policy=paths.POLICIES / "validator.yaml",
                               on_name=(lambda name: on_start("test", name)) if on_start else None) as sb:
            transfer.push_dir(sb, holdouts, "/sandbox/holdouts")
            openshell.exec(sb, ["mkdir", "-p", "/sandbox/out"])
            ran = openshell.exec(sb, ["sh", "-c", STUBS], timeout=test_limit)
            openshell.exec(sb, ["sh", "-c", COLLECT_STUBS, "sh", RESULTS])
            transfer.pull_dir(sb, RESULTS, pulled)
        data = (pulled / "stubs.json").read_bytes() if (pulled / "stubs.json").is_file() else b""
        try:
            value = json.loads(data)
        except ValueError:
            value = None
        if not isinstance(value, dict):
            words = ran.stderr[-HARNESS_LOG_KEEP:]
            (out / "harness.log").write_bytes(words)
            raise NoResults("the stubs check produced no report", _fault_kind(words))
        (out / "stubs.json").write_bytes(data)
        return ran.returncode


PART_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


@dataclass(frozen=True)
class Part:
    """One source of a joint validation: where its commit is, how it is built, and the sandbox it is built in."""
    name: str                    # also its folder under /sandbox/built
    bundle: Path
    build_cmd: str
    built_dir: str
    image: str | None = None     # none: the configured base image
    policy: str | None = None    # the build sandbox's policy text; none: the validator's
    max_mb: int = 200
    build_limit: int = 1800


def validate_joint(*, parts: Sequence[Part], holdouts: Path, out: Path, test_image: str | None = None,
                   label: str = "unlabelled", seed: int = 0, on_start: Callable[[str, str], None] | None = None,
                   test_limit: int = 3600) -> int:
    """Build each part in a sandbox of its own, then test them all in one. Returns the harness's exit status.

    Each built folder is unpacked at /sandbox/built/<part name>, under a seal that lets it write there and nowhere
    else, so one part cannot write over another. The programs under test can read every part's built folder, since
    they are tested together, and can write none of them. The hidden tests' entry points name a part's folder first.
    A part that does not build is a BuildFailed naming it; no test sandbox is then made."""
    names = [part.name for part in parts]
    if not parts or len(set(names)) != len(names) or not all(PART_NAME.fullmatch(name) for name in names):
        raise ValueError("a joint validation needs parts with distinct names of lower-case letters, digits, - and _")
    for part in parts:
        rel = PurePosixPath(part.built_dir)
        if not part.built_dir or rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"built_dir must be a relative path inside the source: {part.built_dir!r}")
    validator = paths.POLICIES / "validator.yaml"
    out.mkdir(parents=True, exist_ok=True)
    for name in (*RESULT_FILES, "harness.log", *(f"build-{each}.log" for each in names)):
        (out / name).unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        archives: list[tuple[Path, str, int, str | None, Path]] = []
        for part in parts:
            policy = validator
            if part.policy is not None:
                policy = Path(tmp) / f"policy-{part.name}.yaml"
                policy.write_text(part.policy)
            log = out / f"build-{part.name}.log"
            built = _build(Path(tmp), key=part.name, image=part.image or paths.base(), policy=policy, source=None,
                           bundle=part.bundle, branch=BUILD_BRANCH, build_cmd=part.build_cmd,
                           built_dir=part.built_dir, max_mb=part.max_mb, build_limit=part.build_limit,
                           log=log, on_start=on_start, part=part.name)
            archives.append((built, f"{BUILT}/{part.name}", part.max_mb * 1024 * 1024, part.name, log))
        return _test(archives, tmp=Path(tmp), image=test_image or paths.base(), policy=validator, holdouts=holdouts, out=out,
                     label=label, seed=seed, mutants=False, test_limit=test_limit, on_start=on_start)


def _keep_results(pulled: Path, out: Path, wanted: list[str]) -> None:
    """Copy the result files into out, once each one is a JSON object. Nothing is copied on error."""
    checked: dict[str, bytes] = {}
    for name in wanted:
        if not (pulled / name).is_file():
            raise NoResults(f"the test stage produced no {name}")
        data = (pulled / name).read_bytes()
        try:
            value = json.loads(data)
        except ValueError:
            raise NoResults(f"{name} from the test stage is not JSON") from None
        if not isinstance(value, dict):
            raise NoResults(f"{name} from the test stage is not a JSON object")
        checked[name] = data
    for name, data in checked.items():
        (out / name).write_bytes(data)


_without = guard.without


def _discard(out: Path) -> None:
    """Remove everything a failed worker run may have left in out."""
    shutil.rmtree(out / "repo", ignore_errors=True)
    for name in ("stdout.txt", "stderr.txt"):
        (out / name).unlink(missing_ok=True)


def _keep_output(out: Path, ran: session.Ran) -> None:
    """Write the command's output into out. It is already redacted."""
    (out / "stdout.txt").write_bytes(ran.stdout)
    (out / "stderr.txt").write_bytes(ran.stderr)


@contextmanager
def _beating(sb: session.WorkerSession) -> Iterator[None]:
    """Beat once now and then every BEAT_EVERY_S until the block ends, so the supervisor leaves the command alone."""
    sb.beat()
    done = threading.Event()

    def keep_beating() -> None:
        while not done.wait(BEAT_EVERY_S):
            try:
                sb.beat()
            except SandboxError:
                pass   # the command finds out for itself that the sandbox is gone

    beater = threading.Thread(target=keep_beating, daemon=True)
    beater.start()
    try:
        yield
    finally:
        done.set()
        beater.join(30)


def worker(*, repo: Path, spec: Path, command: list[str], out: Path, image: str | None = None,
           token_file: Path | None = paths.TOKEN_FILE, timeout: int = 3600) -> WorkerResult:
    """Run a command in a worker sandbox holding one repo and its spec.

    The token is handed to a provider and never enters the sandbox, which sees a placeholder.
    As a backstop, the repo is pulled into a temporary folder, scanned, and moved into out only
    when the token appears nowhere in it. Output is redacted in memory before anything is written.
    If anything fails, out is left without the repo. The output files stay (redacted) when the
    command had finished, and are absent when it had not.
    """
    token = token_file.read_text().strip() if token_file is not None and token_file.is_file() else ""
    if (out / "repo").exists():
        raise ValueError(f"{out / 'repo'} already exists; give an empty output folder")
    out.mkdir(parents=True, exist_ok=True)
    credential = session.Credential("subscription", token) if token else None
    ran: session.Ran | None = None
    try:
        with session.open_worker(repo=repo, spec=spec, credential=credential, image=image or paths.base()) as sb:
            with _beating(sb):
                ran = sb.run(command, timeout=timeout)
            if ran.timed_out:
                raise openshell.SandboxTimeout(f"the command timed out after {timeout}s")
            withheld = sb.pull_repo(out / "repo")
        _keep_output(out, ran)
    except SandboxError as exc:
        _discard(out)
        if ran is not None and not ran.timed_out:
            _keep_output(out, ran)
        # An error from inside the sandbox can quote a file name or output the worker chose.
        raise _without(exc, token) from None
    except BaseException:
        _discard(out)
        if ran is not None and not ran.timed_out:
            _keep_output(out, ran)
        raise
    return WorkerResult(ran.exit_code, token_seen=ran.secret_seen or withheld is not None, withheld=withheld)


def build_image(name: str | None = None, build_args: Sequence[str] = ()) -> str:
    """Build the local Docker image OpenShell starts sandboxes from: `name`, or the configured base image."""
    return image.build(name, build_args)


def build_reader(base: str) -> str:
    """Build airlock's reader layer on the base image just built, so the two never drift apart."""
    return layers.build_reader(base)
