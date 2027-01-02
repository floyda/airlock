"""The sandbox package, as the engine uses it. The only engine module that reads a credential's secret."""
from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from airlock_sandbox import guard, image, launcher, openshell, owners, paths, policies, session

from . import lane_images, lanes
from .faults import Fault


COMMAND_SECONDS = 60   # how long a credential command may take; a store may wait for a passphrase


def secret(credential: lanes.Credential) -> str:
    """The secret, read from the credential's file or printed by its command, with white space at either end gone.
    Asked afresh at each worker start, so a token renewed after a refused login is the one used. A failure stops
    the run as misconfigured; its message names the file, or the command's program and exit status, and never
    a word the command printed, on either stream, since a tool that goes wrong may print the secret anywhere."""
    if credential.file is not None:
        try:
            found = credential.file.read_text().strip()
        except (OSError, ValueError):
            raise Fault("misconfigured", f"the credential file cannot be read: {credential.file}") from None
        if not found:
            raise Fault("misconfigured", f"the credential file is empty: {credential.file}")
        return found
    assert credential.command is not None
    program = credential.command[0]
    try:
        # No shell, no input: the operator's own command from the lane file, never anything a worker wrote.
        ran = subprocess.run(list(credential.command), stdin=subprocess.DEVNULL, capture_output=True,
                             timeout=COMMAND_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        raise Fault("misconfigured", f"the credential command ran past {COMMAND_SECONDS}s: {program}") from None
    except OSError:
        raise Fault("misconfigured", f"the credential command could not be started: {program}") from None
    if ran.returncode != 0:
        raise Fault("misconfigured", f"the credential command exited with status {ran.returncode}: {program}")
    try:
        found = ran.stdout.decode().strip()
    except UnicodeDecodeError:
        raise Fault("misconfigured", f"the credential command printed what is not UTF-8 text: {program}") from None
    if not found:
        raise Fault("misconfigured", f"the credential command printed nothing: {program}")
    return found


class Real:
    def __init__(self, base: str = paths.DEFAULT_IMAGE) -> None:
        self.base = base   # the base image the lane file goes by: its base_image, else the default

    def open_worker(self, *, bundle: Path, branch: str, identity: tuple[str, str], spec: Path,
                    credential: lanes.Credential | None, on_start: Callable[[str], None],
                    meter: dict | None = None, image: str | None = None,
                    packages: Sequence[str] = ()) -> session.WorkerSession:
        held = None
        if credential is not None:
            # The value goes to the session and nowhere else; the session hands it to a provider, not the sandbox.
            held = session.Credential(credential.kind, secret(credential))
        return session.open_worker(bundle=bundle, branch=branch, identity=identity, spec=spec, credential=held,
                                   on_start=on_start, policy=self.policy(meter, packages),
                                   image=image or self.base)

    def open_reader(self, *, spec: Path, cases: Path, answer_format: Path, credential: lanes.Credential | None,
                    on_start: Callable[[str], None], meter: dict | None = None,
                    image: str | None = None) -> session.WorkerSession:
        """A reader's sandbox: the worker's policy (with the meter attached when there is one), no package host."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_reader(spec=spec, cases=cases, answer_format=answer_format, credential=held,
                                   on_start=on_start, policy=self.policy(meter), image=image or self.base)

    def open_checker(self, *, spec: Path, cases: Path, change: Path, credential: lanes.Credential | None,
                     on_start: Callable[[str], None], meter: dict | None = None, image: str | None = None,
                     format_change: Path | None = None, answer_format: Path | None = None) -> session.WorkerSession:
        """The checker's sandbox: as a reader's, holding the change to the spec in place of the answer format. When
        the format has changed too, it holds that change and the format as it is now."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_checker(spec=spec, cases=cases, change=change, format_change=format_change,
                                    answer_format=answer_format, credential=held, on_start=on_start,
                                    policy=self.policy(meter), image=image or self.base)

    def open_writer(self, *, spec: Path, cases: Path, shape: Path, wanted: Path, credential: lanes.Credential | None,
                    on_start: Callable[[str], None], meter: dict | None = None,
                    image: str | None = None) -> session.WorkerSession:
        """The case writer's sandbox: as a reader's, holding every chunk's cases, the shape of a case and what is
        wanted in place of one chunk and the answer format."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_writer(spec=spec, cases=cases, shape=shape, wanted=wanted, credential=held,
                                   on_start=on_start, policy=self.policy(meter), image=image or self.base)

    def open_explainer(self, *, spec: Path, disagreements: Path, answer_format: Path,
                       credential: lanes.Credential | None, on_start: Callable[[str], None],
                       meter: dict | None = None, image: str | None = None) -> session.WorkerSession:
        """The explainer's sandbox: as a reader's, holding the cases that did not agree in place of a chunk."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_explainer(spec=spec, disagreements=disagreements, answer_format=answer_format,
                                      credential=held, on_start=on_start, policy=self.policy(meter),
                                      image=image or self.base)

    def open_drafter(self, *, evidence: Path, credential: lanes.Credential | None, on_start: Callable[[str], None],
                     meter: dict | None = None, image: str | None = None) -> session.WorkerSession:
        """The sandbox of the drafter of lessons: as a reader's, holding the evidence and no specification."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_drafter(evidence=evidence, credential=held, on_start=on_start, policy=self.policy(meter),
                                    image=image or self.base)

    def open_reviewer(self, *, bundle: Path, branch: str, identity: tuple[str, str], spec: Path, ticket: Path,
                      credential: lanes.Credential | None, on_start: Callable[[str], None], meter: dict | None = None,
                      image: str | None = None) -> session.WorkerSession:
        """A reviewer's sandbox: the repository as a worker has it, with no package host open."""
        held = None
        if credential is not None:
            held = session.Credential(credential.kind, secret(credential))
        return session.open_reviewer(bundle=bundle, branch=branch, identity=identity, spec=spec, ticket=ticket,
                                     credential=held, on_start=on_start, policy=self.policy(meter),
                                     image=image or self.base)

    def redactor(self, credential: lanes.Credential | None) -> Callable[[bytes], bytes]:
        """What takes the credential out of data, as a worker session's redact does, for a stage with no session."""
        found = secret(credential) if credential is not None else ""
        return lambda data: guard.redact(data, found)

    def policy(self, meter: dict | None, packages: Sequence[str] = ()) -> str | None:
        """The worker policy's text when it differs from the file: with the meter attached, or package hosts open."""
        return policies.worker(meter=meter, packages=packages) if meter is not None or packages else None

    def validate(self, *, bundle: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path, label: str,
                 test_limit: int, max_mb: int, on_start: Callable[[str, str], None],
                 build_image: str | None = None, test_image: str | None = None, packages: Sequence[str] = (),
                 build_limit: int = 1800) -> int:
        return launcher.validate(bundle=bundle, build_cmd=build_cmd, built_dir=built_dir, holdouts=holdouts,
                                 out=out, label=label, test_limit=test_limit, max_mb=max_mb, on_start=on_start,
                                 image=build_image or self.base, test_image=test_image,
                                 build_policy=policies.build(packages) if packages else None,
                                 build_limit=build_limit)

    def trace(self, *, bundle: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path, wanted: Path,
              tracer: Path | None, test_limit: int, max_mb: int, on_start: Callable[[str, str], None],
              build_image: str | None = None, test_image: str | None = None, packages: Sequence[str] = (),
              build_limit: int = 1800) -> None:
        """Build and test as `validate` does, with the hidden tests played to see which functions each one runs:
        out/trace.json. Nothing is judged."""
        launcher.validate(bundle=bundle, build_cmd=build_cmd, built_dir=built_dir, holdouts=holdouts, out=out,
                          test_limit=test_limit, max_mb=max_mb, on_start=on_start, image=build_image or self.base,
                          test_image=test_image, build_policy=policies.build(packages) if packages else None,
                          build_limit=build_limit, wanted=wanted, tracer=tracer)

    def validate_joint(self, *, parts: Sequence[launcher.Part], holdouts: Path, out: Path, test_image: str, label: str,
                       test_limit: int, on_start: Callable[[str, str], None]) -> int:
        return launcher.validate_joint(parts=parts, holdouts=holdouts, out=out, test_image=test_image, label=label,
                                       test_limit=test_limit, on_start=on_start)

    def stubs(self, *, holdouts: Path, out: Path, image: str | None, test_limit: int,
              on_start: Callable[[str, str], None]) -> int:
        return launcher.stubs(holdouts=holdouts, out=out, image=image or self.base, test_limit=test_limit,
                              on_start=on_start)

    def delete(self, name: str) -> None:
        openshell.delete(name)

    def kill(self, name: str, *, timeout: int) -> None:
        """The watchdog's delete of a worker sandbox: the list ask and the delete each bounded by timeout."""
        openshell.delete(name, timeout=timeout)

    def image(self) -> dict:
        """The image sandboxes start from: its name, its id, and the harness hash it is labelled with."""
        return image.inspect(self.base)

    def reader_image(self, lane: lanes.Agreement | lanes.Lane) -> str:
        """The image an agreement lane's readers, checkers and explainers start from, and a ticket lane's
        drafter of lessons: airlock's reader layer on the base, or the agreement lane's own layer on that. Raises
        Fault (misconfigured) when it is not built."""
        return lane_images.for_readers(lane, self.base)

    def names(self, *, timeout: int = 300) -> set[str]:
        return openshell.names(timeout=timeout)

    def strays(self) -> list[str]:
        """Airlock sandboxes on this machine that no live process owns: left by a killed engine, here or elsewhere."""
        return owners.strays(openshell.names())
