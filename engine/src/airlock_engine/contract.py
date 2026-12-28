"""What a project must provide for a lane to run. The document for people and the brief a worker is given are
both made from the rules here, so the two cannot say different things. Nothing here names a language, a package
manager or a toolchain: those belong to the project (tools/check_generic.py holds this file to it)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import lanes

Told = Callable[[lanes.Lane, Sequence[tuple[str, str]]], str | None]


@dataclass(frozen=True)
class Rule:
    title: str
    people: str   # the paragraph in docs/project-contract.md
    worker: Told  # the worker's sentence for a lane, or None when the rule does not apply to it


def _build(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str:
    return (f"Your commit is built with `{lane.build.command}`, run in the top folder of the repository, in a fresh "
            f"sandbox that holds only your commit. It must leave the finished program in `{lane.build.built_dir}`, "
            f"no larger than {lane.build.max_mb} MB.")


def _alone(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str:
    return (f"Only `{lane.build.built_dir}` is taken to where the program is tested: a different image, with no "
            f"network and none of your build tools. Everything the program needs when it runs, its dependencies "
            f"included, must be inside `{lane.build.built_dir}`.")


def _entry(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str | None:
    if not entry:
        return None
    listed = "".join(f"\n- `{name}`: `{lane.build.built_dir}/{path}`" for name, path in entry)
    return f"The tests start these programs, which the build must leave executable at these paths:{listed}"


def _network(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str:
    if not lane.packages:
        return ("Apart from the model you are running on, there is no network, and the build has none at all. Use "
                "only what is already installed.")
    hosts = ", ".join(f"`{host}`" for host in lane.packages)
    return (f"You and the build can download from {hosts} over HTTPS (downloads only). Nothing else on the network "
            "can be reached from the build, and from you only the model you are running on.")


def _lock(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str | None:
    if not lane.packages:
        return None
    where = f" at `{lane.lock}`" if lane.lock else ""
    return (f"Name every dependency, at an exact version, in a lock file{where}, and commit it: the build then "
            "fetches exactly what you tested with, and a reviewer sees what was added.")


def _environment(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str:
    return ("Environment variables set when an image is built do not reach your commands or the build, and "
            "programs are found on the default path only. Set what your tools need inside the build command or "
            "its script. The repository and `/tmp` are the only places you can write: keep caches there.")


def _images(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str | None:
    if lane.images is None or lane.host_images:
        return None   # definitions kept on the host are not the worker's to change, nor to know of
    return (f"The project's two image definitions are `{lane.images.dev}` (where you and the build run) and "
            f"`{lane.images.run}` (where the finished program is tested). You may change them in your commit, but "
            "a change takes effect only after a person has merged it: this run uses the images as they are on the "
            "base branch. If you need something they lack, say so in your summary.")


def _own(lane: lanes.Lane, entry: Sequence[tuple[str, str]]) -> str:
    return (f"You run in the same image as the build, so you can run `{lane.build.command}` and every tool that "
            "image holds yourself, as often as you like, before you commit. A tool you would need to check your own "
            "work belongs in the dev image, never in the image the program is tested in.")


RULES: tuple[Rule, ...] = (
    Rule("The build command",
         "`build.command` is run in the repository's top folder, in a fresh sandbox that holds one commit and "
         "nothing else, for at most `budgets.stage_minutes`. It must leave the finished program in "
         "`build.built_dir`, no larger than `build.max_mb` megabytes. A build that fails, or leaves no such folder, "
         "is the work's own failure, and the worker is shown the end of its output.", _build),
    Rule("Checking the work where it is written",
         "The worker's sandbox starts from the dev image, as the build sandbox does. So a worker may run the build "
         "command, and every tool the dev image holds, as often as it likes while it works. A tool the worker uses "
         "to check its own work, such as one that shows it what it built, belongs in the dev image, never in the "
         "run image: the hidden tests' sandbox is not changed for it. The build that is judged is still made "
         "afresh, from the commit alone, in a sandbox of its own.", _own),
    Rule("The built folder stands alone",
         "Only `build.built_dir` is carried to the test sandbox. That sandbox starts from the run image, has no "
         "network, and holds none of the build's tools. Everything the program needs when it runs, its "
         "dependencies included, must be in the built folder or in the run image.", _alone),
    Rule("Entry points",
         "The hidden tests start the program by the paths their manifest names, relative to the built folder. The "
         "worker is told those names and paths, and, after each attempt, which acceptance criteria are met and, for "
         "each that is not, how many of the hidden checks under it fail out of how many: nothing else about the "
         "tests.", _entry),
    Rule("Package hosts",
         "`packages` lists the hosts the worker sandbox and the build sandbox may download from. They are open on "
         "port 443 for downloads only, to every program in those two sandboxes. Beyond them, the worker reaches "
         "only the model it runs on, through the credential's provider; the build reaches nothing else, and the "
         "test sandbox has no network whatever the lane says. A lane that lists none gives the build no network, "
         "and the worker its model alone.",
         _network),
    Rule("The lock file",
         "A project that downloads dependencies commits a lock file that names each at an exact version, so that "
         "the build fetches what the worker tested with. `lock` gives its path; a pull request then says whether "
         "it changed.", _lock),
    Rule("The environment in a sandbox",
         "`ENV` lines in an image definition do not reach commands run in a sandbox. Programs are found on the "
         "default path (`/usr/local/sbin`, `/usr/local/bin`, `/usr/sbin`, `/usr/bin`, `/sbin`, `/bin`), so an image "
         "puts its tools there, and anything else is set inside the build command or its script. A worker and a "
         "build may read `/usr`, `/lib`, `/etc`, `/bin` and `/sbin`, and write the repository and `/tmp`. The base "
         "image also holds what airlock itself needs to run; a project must not rely on it, and names what it "
         "needs in its own definitions.", _environment),
    Rule("The two images",
         "`images.dev` is the definition of the image the worker and the build run in; `images.run` is the image "
         "the finished program is tested in. Each begins `ARG AIRLOCK_BASE` and `FROM ${AIRLOCK_BASE}` and has no "
         "other `FROM`. Each is built with no build context, so it cannot copy files from the repository. The host "
         "builds both from the base branch, with `airlock images`, and never from a ticket's branch: a worker may "
         "propose a change to either in its pull request, and it takes effect once a person has merged it and "
         "built the images again. An image that changes the harness under `/opt/airlock` is refused. `ARG AIRLOCK_BASE` "
         "has no default, since airlock always names the base when it builds, so Docker's `InvalidDefaultArgInFrom` "
         "warning is expected. The base image holds a language runtime and its package manager in `/usr/local`, "
         "for airlock's own tools. An image that installs another version of either there removes the base's "
         "first, since two versions of a package manager in one folder can break it, and installs any system "
         "library the new version needs.", _images),
)

HEAD = ("# What a project provides\n\n"
        "Written from `airlock_engine/contract.py`; do not edit by hand. `airlock init` puts a copy in a new "
        "project. Each section is a rule the project must keep for a lane to run; the worker is told the same "
        "rules, filled in from the lane, at the start of every stage.\n")


def document() -> str:
    """docs/project-contract.md."""
    return HEAD + "".join(f"\n## {rule.title}\n\n{rule.people}\n" for rule in RULES)


NAMING = ("Do not name the tools used to run this work, or the acceptance criteria's ids, in anything you "
          "commit.")


GUIDELINES = ("This project keeps guidelines for its code in `{}`. Read them before you start and follow them. You may "
              "not change that file.")


def brief(lane: lanes.Lane, entry_points: Sequence[tuple[str, str]]) -> str:
    """What the worker is told the project must provide, for this lane. The lane's own values go in as written:
    they are the owner's. The entry points are the hidden tests' and were checked plain before they got here. A
    lane that refuses words gets one fixed sentence about them, never the list; a lane with guidelines gets where
    they are in the repository."""
    said = [text for rule in RULES if (text := rule.worker(lane, entry_points)) is not None]
    if lane.footprint is not None and (lane.footprint.words or lane.footprint.criteria):
        said.append(NAMING)
    if lane.quality is not None and lane.quality.guidelines is not None:
        said.append(GUIDELINES.format(lane.quality.guidelines))
    return "\n\n".join(said) + "\n"


if __name__ == "__main__":
    print(document(), end="")
