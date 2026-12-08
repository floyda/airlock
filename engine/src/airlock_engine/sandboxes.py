"""The sandbox package, as the engine uses it. The only engine module that reads a credential file."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from airlock_sandbox import image, launcher, openshell, owners, paths, policies, session

from . import lanes
from .faults import Fault


class Real:
    def open_worker(self, *, bundle: Path, branch: str, identity: tuple[str, str], spec: Path,
                    credential: lanes.Credential | None, on_start: Callable[[str], None],
                    meter: dict | None = None, image: str | None = None,
                    packages: Sequence[str] = ()) -> session.WorkerSession:
        held = None
        if credential is not None:
            try:
                secret = credential.file.read_text().strip()
            except (OSError, ValueError):
                raise Fault("misconfigured", f"the credential file cannot be read: {credential.file}") from None
            if not secret:
                raise Fault("misconfigured", f"the credential file is empty: {credential.file}")
            # The value goes to the session and nowhere else; the session hands it to a provider, not the sandbox.
            held = session.Credential(credential.kind, secret)
        return session.open_worker(bundle=bundle, branch=branch, identity=identity, spec=spec, credential=held,
                                   on_start=on_start, policy=self.policy(meter, packages),
                                   image=image or paths.IMAGE)

    def policy(self, meter: dict | None, packages: Sequence[str] = ()) -> str | None:
        """The worker policy's text when it differs from the file: with the meter attached, or package hosts open."""
        return policies.worker(meter=meter, packages=packages) if meter is not None or packages else None

    def validate(self, *, bundle: Path, build_cmd: str, built_dir: str, holdouts: Path, out: Path, label: str,
                 test_limit: int, max_mb: int, on_start: Callable[[str, str], None],
                 build_image: str | None = None, test_image: str | None = None, packages: Sequence[str] = (),
                 build_limit: int = 1800) -> int:
        return launcher.validate(bundle=bundle, build_cmd=build_cmd, built_dir=built_dir, holdouts=holdouts,
                                 out=out, label=label, test_limit=test_limit, max_mb=max_mb, on_start=on_start,
                                 image=build_image or paths.IMAGE, test_image=test_image,
                                 build_policy=policies.build(packages) if packages else None,
                                 build_limit=build_limit)

    def validate_joint(self, *, parts: Sequence[launcher.Part], holdouts: Path, out: Path, test_image: str, label: str,
                       test_limit: int, on_start: Callable[[str, str], None]) -> int:
        return launcher.validate_joint(parts=parts, holdouts=holdouts, out=out, test_image=test_image, label=label,
                                       test_limit=test_limit, on_start=on_start)

    def delete(self, name: str) -> None:
        openshell.delete(name)

    def kill(self, name: str, *, timeout: int) -> None:
        """The watchdog's delete of a worker sandbox: the list ask and the delete each bounded by timeout."""
        openshell.delete(name, timeout=timeout)

    def image(self) -> dict:
        """The image sandboxes start from: its name, its id, and the harness hash it is labelled with."""
        return image.inspect()

    def names(self, *, timeout: int = 300) -> set[str]:
        return openshell.names(timeout=timeout)

    def strays(self) -> list[str]:
        """Airlock sandboxes on this machine that no live process owns: left by a killed engine, here or elsewhere."""
        return owners.strays(openshell.names())
