"""Takes the worker's new commits out of its sandbox as one bundle, into the host's clone, and pushes the branch."""
from __future__ import annotations

import fnmatch
from pathlib import Path

from airlock_sandbox.openshell import SandboxError

from .. import crossing, faults, gitio, words
from ..context import Context
from ..faults import Fault
from ..graph import StageNode

WORKFLOWS_REFUSED = "the commit changes CI workflows"
WORDS_REFUSED = "the commit holds a word the lane refuses"
PROTECTED_REFUSED = "the commit changes a path the lane protects"


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    prepared = ctx.out("prepare")
    clone, branch = Path(prepared["clone"]), prepared["branch"]
    before = gitio.rev(clone, branch)
    if ctx.session is None:
        # The engine was restarted, so the sandbox is gone. If this stage had already taken the worker's
        # commit before it was interrupted, the clone has it: finish the push. Otherwise the work is lost.
        start = ctx.out("implement")["start_commit"]
        if before == start:
            raise Fault("worker_lost", "there is no worker sandbox to collect from")
        ctx.services.forge.push(clone, ctx.lane.repo.name, branch)
        return "new_commit", {"before": start, "after": before, "pushed": True}
    # Only one file comes out: a bundle of the worker's commits beyond the branch, made in the sandbox. The
    # worker's repository, its settings and its working tree stay behind, so no git here ever reads them.
    file = ctx.stage_dir() / "commits.bundle"
    try:
        refused = ctx.session.pull_commits(file, before)
    except SandboxError as exc:
        raise Fault("worker_lost", (str(exc).strip().splitlines() or ["the commits could not be taken out"])[0]) from None
    # A bundle that is refused counts as no commit, and the ledger says why, so the two can be told apart.
    def on_refused(reason: str) -> None:
        ctx.event("repo_refused", {"reason": reason})

    if refused is not None:
        on_refused(refused)
    after = gitio.fetch_bundle(clone, file, base=before, on_refused=on_refused) if refused is None and file.exists() else None
    if after is not None and after != before:
        # Checked for the credential in the host's own clone, as a stream; found, nothing of it goes further.
        withheld = ctx.session.scan(clone, before, after)
        if withheld is not None:
            gitio.forget_fetch(clone)
            file.unlink(missing_ok=True)
            raise Fault("secret_in_repo", withheld)
    if refused is None and not file.exists() and ctx.out("implement").get(faults.REFUSED):
        # Not a worker with nothing more to try, nor one that leaves its attempt as it is: its model declined.
        raise Fault("model_refused", faults.declined("do this work", ctx.out("implement").get("model")),
                    ended_by=faults.REFUSED)
    # Only a commit that builds on the branch counts: nothing uncommitted, nothing that rewrites what was pushed.
    if after is None or after == before or not gitio.is_ancestor(clone, before, after):
        return "no_commit", {"before": before, "after": before, "pushed": False}
    # What is pushed is run by the forge if it is CI configuration: worker code outside any sandbox. The whole
    # branch is compared with the base, since the push publishes the branch's tip.
    if not ctx.lane.repo.allow_workflows and gitio.changes_ci(clone, prepared["base_commit"], after,
                                                               **_ci_rule(ctx, prepared, clone)):
        ctx.event("repo_refused", {"reason": WORKFLOWS_REFUSED})
        return "no_commit", {"before": before, "after": before, "pushed": False, "refused": "workflows"}
    # The project's own checks and build decide what passes, so a lane may keep a worker from changing them.
    if ctx.lane.guarded and (hit := _protected_path(ctx.lane.guarded, clone, prepared["base_commit"], after)):
        ctx.event("repo_refused", {"reason": PROTECTED_REFUSED})
        return "no_commit", {"before": before, "after": before, "pushed": False, "refused": "protected",
                             "path": hit}
    # A lane that keeps its product free of the tool refuses a commit holding one of its words, as CI changes are
    # refused: the message of each new commit, and the paths and lines the branch adds over the base.
    if (matcher := words.for_lane(ctx.lane, ctx.ticket().gate if ctx.lane.footprint is not None else None)) and (found := _refused_word(matcher, clone, prepared["base_commit"], before, after)):
        ctx.event("repo_refused", {"reason": WORDS_REFUSED})
        return "no_commit", {"before": before, "after": before, "pushed": False, "refused": "words", **found}
    # The branch moves before the push. A failed push is safe only because forge_unreachable and push_refused stop
    # the run and a resume, with no session, takes the recovery path above, which pushes the branch tip. If either
    # fault is ever retried in the same process, this stage would find after == before and wrongly say no_commit.
    gitio.set_branch(clone, branch, after)
    ctx.services.forge.push(clone, ctx.lane.repo.name, branch)
    return "new_commit", {"before": before, "after": after, "pushed": True}


def _ci_rule(ctx: Context, prepared: dict, clone: Path) -> dict[str, tuple[str, ...]]:
    """The folders and files the run's CI rule guards. The rule prepare recorded; when it recorded none (a run
    prepared before the rule was, or while the lane allowed workflows), the forge's rule now. A record that is not
    a rule stops the run: the check is never skipped."""
    rule = prepared.get("ci_rule")
    if rule is None:
        rule = ctx.services.forge.ci_rule(ctx.lane.repo.name, clone, prepared["base_commit"])
    if not (isinstance(rule, dict) and all(isinstance(rule.get(key), list) and all(isinstance(each, str)
                                                                                    for each in rule[key])
                                           for key in ("folders", "files"))):
        raise Fault("misconfigured", "the run's recorded CI rule cannot be read")
    return {"folders": tuple(rule["folders"]), "files": tuple(rule["files"])}


def _protected_path(patterns: tuple[str, ...], clone: Path, base: str, tip: str) -> str | None:
    """The first path the branch changes over the base (added, changed, removed or moved) that a pattern matches:
    one with no slash matches a file's name in any folder, one with a slash the whole path. Compared without regard
    to case, as the CI rule is."""
    for path in gitio.touched(clone, base, tip):
        folded = path.casefold()
        name = folded.rsplit("/", 1)[-1]
        for pattern in patterns:
            wanted = pattern.casefold()
            if fnmatch.fnmatchcase(folded if "/" in wanted else name, wanted):
                return path
    return None


def _refused_word(matcher: words.Matcher, clone: Path, base: str, before: str, after: str) -> dict | None:
    """The first refused word and where it is, or None when there is none. A diff or a message that cannot be read
    refuses the commit, with no word: the check is never skipped."""
    said = gitio.messages(clone, before, after)
    added = gitio.added_text(clone, base, after)
    if said is None or added is None:
        return {"word": None, "where": None}
    for message in said:
        if (word := matcher.first(message)) is not None:
            return {"word": word, "where": {"kind": "message"}}
    for each in added:
        if each.new and (word := matcher.first(each.path)) is not None:
            return {"word": word, "where": {"kind": "path", "path": each.path}}
        if (found := matcher.first_at(each.text)) is not None:
            number = each.numbers[each.text.count("\n", 0, found[0])]
            # A line number too large to cross is given as the file alone.
            where = ({"kind": "line", "path": each.path, "line": number} if number <= crossing.MAX_COUNT
                     else {"kind": "path", "path": each.path})
            return {"word": found[1], "where": where}
    return None
