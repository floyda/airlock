"""airlock's skills for the owner: Claude Code skills shipped inside airlock, for the steps that are the owner's, done
with Claude beside them. `airlock skills install` copies them, as text, to ~/.claude/skills/airlock-<name>/ or to a
folder's own .claude/skills/. Nothing is run, and airlock never starts Claude Code.

A skill goes nowhere a worker or a reader is handed: never into a checkout of a repository a lane runs, a spec,
cases, answers, tickets or hidden-tests folder, or airlock's own run records. What a worker is told stays in
crossing.py."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from . import __version__, lanes

SHIPPED = Path(__file__).parent / "skills"
PREFIX = "airlock-"
STAMP = ".airlock-skill.json"   # beside an installed skill: the hash of what airlock wrote there
MAX_BYTES = 256 * 1024          # the most of one installed file that is read to compare it


class SkillError(Exception):
    """Why skills cannot be installed: plain lines."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def shipped() -> dict[str, dict[str, bytes]]:
    """Each skill airlock ships, by name: its files, by name, as bytes. A skill is a folder holding SKILL.md."""
    found: dict[str, dict[str, bytes]] = {}
    for folder in sorted(SHIPPED.iterdir()) if SHIPPED.is_dir() else []:
        if folder.is_dir() and (folder / "SKILL.md").is_file():
            found[folder.name] = {each.name: each.read_bytes() for each in sorted(folder.iterdir()) if each.is_file()}
    return found


def user_folder() -> Path:
    """The owner's own Claude Code skills, there in every session on this machine."""
    return Path.home() / ".claude" / "skills"


def project_folder(folder: Path) -> Path:
    return folder / ".claude" / "skills"


def _hash(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + files[name] + b"\0")
    return "sha256:" + digest.hexdigest()


def _found(where: Path) -> dict[str, bytes] | None:
    """The files of an installed skill, but airlock's stamp; None when a file cannot be read or is too large."""
    files: dict[str, bytes] = {}
    for each in sorted(where.iterdir()):
        if each.name == STAMP:
            continue
        if each.is_symlink() or not each.is_file() or each.stat().st_size > MAX_BYTES:
            return None
        files[each.name] = each.read_bytes()
    return files


def state(folder: Path, name: str) -> str:
    """missing, current (as shipped), older (airlock wrote it and nobody changed it since, but airlock now ships
    another), or changed (by hand, or not written by airlock)."""
    where = folder / f"{PREFIX}{name}"
    if not where.exists() and not where.is_symlink():
        return "missing"
    if where.is_symlink() or not where.is_dir():
        return "changed"
    try:
        files = _found(where)
        stamp = json.loads((where / STAMP).read_text())
    except (OSError, ValueError):
        return "changed"
    if files is None or not isinstance(stamp, dict) or stamp.get("sha256") != _hash(files):
        return "changed"
    return "current" if files == shipped().get(name) else "older"


def _write(where: Path, files: dict[str, bytes]) -> None:
    """Write the skill's files, each whole or not at all, then the stamp. Files airlock no longer ships are removed."""
    where.mkdir(parents=True, exist_ok=True)
    for each in where.iterdir():
        if each.name not in files and each.name != STAMP and each.is_file() and not each.is_symlink():
            each.unlink()
    for name, data in {**files, STAMP: (json.dumps({"sha256": _hash(files), "airlock": __version__}) + "\n").encode()}.items():
        handle, staged = tempfile.mkstemp(dir=where, prefix=".airlock-")
        try:
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            os.chmod(staged, 0o644)
            os.replace(staged, where / name)
        except BaseException:
            Path(staged).unlink(missing_ok=True)
            raise


def install(folder: Path, names: list[str] | None, *, force: bool = False) -> list[tuple[str, str]]:
    """Install the named skills, or all of them, into folder. Returns each skill's name and what was done:
    installed, updated, current (left as it was) or changed (changed by hand, and left as it was)."""
    given = shipped()
    wanted = list(given) if not names else list(dict.fromkeys(names))
    if unknown := [name for name in wanted if name not in given]:
        raise SkillError([f"airlock ships no skill {name}; `airlock skills list` names those it ships"
                          for name in unknown])
    done: list[tuple[str, str]] = []
    for name in wanted:
        now = state(folder, name)
        if now == "current":
            done.append((name, "current"))
        elif now == "changed" and not force:
            done.append((name, "changed"))
        else:
            where = folder / f"{PREFIX}{name}"
            if where.is_symlink() or (where.exists() and not where.is_dir()):
                where.unlink()
            _write(where, given[name])
            done.append((name, "installed" if now == "missing" else "updated"))
    return done


def _kept_apart(config: lanes.Config) -> list[tuple[Path, str]]:
    """Every folder the lane file names that a worker or a reader is handed, or that must stay apart from them."""
    places: list[tuple[Path, str]] = [(config.dir / ".airlock", "airlock's own run records")]
    for name, lane in config.lanes.items():
        places += [(lane.spec, f"lane {name}'s spec folder"), (lane.tickets, f"lane {name}'s tickets folder")]
    for name, agree in config.agree.items():
        given = agree.agree
        places += [(given.spec, f"lane {name}'s spec folder"), (given.cases, f"lane {name}'s cases folder"),
                   (given.answers, f"lane {name}'s answers folder")]
    places += [(each, "a hidden-tests folder") for each in lanes.hidden_tests(config)]
    return places


def project_problems(config: lanes.Config, folder: Path) -> list[str]:
    """Why skills may not be installed into folder's .claude/skills: it is inside a folder a lane hands to a worker
    or a reader, or keeps apart from them, or inside a checkout of a repository a lane runs."""
    from . import checks   # here: checks reads this module for its note
    if not folder.is_dir():
        return [f"{folder} is not a folder"]
    # Where the files would go, links followed: a .claude or skills folder that is a link is judged by where it leads.
    target = project_folder(folder)
    found = [f"{folder} is inside {says}; a skill there could reach a worker or a reader"
             for place, says in _kept_apart(config) if lanes.inside(folder, place) or lanes.inside(target, place)]
    existing = next(each for each in (target, target.parent, folder) if each.exists())
    checkout = checks._remotes(existing.resolve())
    if checkout is not None and any(checks._names(url, checkout[0], repo) for url in checkout[1]
                                    for repo in checks._repos(config)):
        found.append(f"{folder} is inside a checkout of a repository a lane runs; a skill there would reach its "
                     "build worker")
    return found


def notes(config: lanes.Config) -> list[str]:
    """For `airlock check`: each installed skill older than the one airlock ships, in the owner's folder and in the
    lane file's own folder."""
    found = []
    places = ((user_folder(), "~/.claude/skills", ""),
              (project_folder(config.dir), str(project_folder(config.dir)), f" --project {config.dir}"))
    for folder, said, flag in places:
        for name in shipped():
            try:
                older = state(folder, name) == "older"
            except OSError:
                older = False
            if older:
                found.append(f"skill {name} in {said} is older than the one airlock ships; airlock skills install"
                             f"{flag} brings it up to date")
    return found
