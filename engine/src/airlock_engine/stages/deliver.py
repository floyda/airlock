"""Pushes the ticket's branch and opens the pull request, or finds the one already open. It never merges."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from .. import crossing, filesize, forge, gitio, words
from ..review import Parts
from ..context import Context
from ..faults import Fault
from ..graph import StageNode
from ..lanes import Lane, Review
from ..summary import Summary, clock, summarise
from ..tickets import Ticket
from . import review

MAX_SUMMARY_BYTES = 16_000


NOT_COUNTED = "The size of this change could not be counted."

# A stage whose own cap auto_raise may put up, in words that name no tool.
CAPPED = {"review": "review", "review_whole": "review of the whole project", "sabotage": "check of the tests"}


def size_line(size: gitio.Size | None, review: Review | None) -> str:
    """The size of the change in fixed plain words, with no Markdown, and a note when it adds more lines than the
    lane's review size. Never a gate: it only tells the owner a ticket came out too big."""
    if size is None:
        return NOT_COUNTED
    line = f"This change adds {size.added} lines and removes {size.removed} lines in {size.files} files"
    line += f", {size.binary} of them binary." if size.binary else "."
    if review is not None and size.added > review.max_added_lines:
        line += f" This is over the lane's review size of {review.max_added_lines} added lines."
    return line


def changes(clone: Path, base: str, tip: str, lane: Lane) -> list[str]:
    """What a reviewer should look at before the code: the size of the change, always; a change to the place later
    work is built and judged in; and whether the dependencies moved. The paths are the lane file's own."""
    found: list[str] = [size_line(gitio.change_size(clone, base, tip), lane.review)]
    # Definitions kept on the host are not in the change: there is nothing for the reviewer to see.
    for role in ("dev", "run") if lane.images is not None and not lane.host_images else ():
        path = getattr(lane.images, role)
        if gitio.changed(clone, base, tip, path):
            found.append(f"**This pull request changes the {role} image definition, `{path}`.** This run used the "
                         "image from the base branch. The change takes effect for later runs once this is merged "
                         "and `airlock images` has been run.")
    if lane.lock is not None:
        if not gitio.changed(clone, base, tip, lane.lock):
            found.append(f"The lock file `{lane.lock}` did not change.")
        elif gitio.show(clone, tip, lane.lock) is None:
            found.append(f"The lock file `{lane.lock}` was deleted.")
        else:
            counted = gitio.line_counts(clone, base, tip, lane.lock)
            found.append(f"The lock file `{lane.lock}` changed" + (
                f": {counted[0]} lines added, {counted[1]} removed." if counted is not None else "."))
    return found


def over_size(ctx: Context) -> list[str]:
    """A line for each file the change leaves over the lane's size limit, and why it was not shortened."""
    return filesize.lines(filesize.final(ctx.signals, ctx.outputs))


def specification(given: dict) -> str | None:
    """Which spec the last worker was handed, as a line for the reviewer; None for a stage that did not say."""
    digest = given.get("spec_hash")
    if not isinstance(digest, str):
        return None
    short = "sha256:" + digest.removeprefix("sha256:")[:12]
    commit = given.get("spec_commit")
    if isinstance(commit, str):
        return f"Specification: commit {commit[:12]} ({short})."
    return f"Specification: {short} (not a clean git checkout)."


def acceptance(verdicts: crossing.Verdicts | None) -> str:
    """The result in fixed words and totals only, for a plain body: no criterion's id and no count of checks."""
    if verdicts is None:
        return "Acceptance: not tested."
    met, total = sum(1 for _, word in verdicts.items if word == "met"), len(verdicts.items)
    return f"Acceptance: passed ({total} of {total})." if met == total else f"Acceptance: not passing ({met} of {total} met)."


def plain(lane: Lane) -> bool:
    """Whether the lane's pull requests carry no word of the tool."""
    return lane.footprint is not None and lane.footprint.body == "plain"


def redacted(ctx: Context, said: str) -> str:
    """The worker's summary with each of the lane's refused words taken out; the ledger is told how many, never
    which."""
    matcher = words.for_lane(ctx.lane)
    if not matcher:
        return said
    text, count = matcher.redact(said)
    if count:
        ctx.event("summary_redacted", {"count": count})
    return text


def _open(read: Parts) -> list[str]:
    return ["## Findings still open", *read.open] if read.open else []


def _notes(read: Parts) -> list[str]:
    return [each for title, said in (("Review notes", read.notes), ("Found and put right", read.fixed),
                                     ("Disputed", read.disputed),
                                     ("Found elsewhere in the project", read.elsewhere)) if said
            for each in (f"## {title}", *said)]


def _cost_line(summary: Summary) -> str:
    """What the run took, and each limit the lane's auto_raise put up on the way, so that a dear ticket is seen."""
    said = [f"Iterations: {summary.iterations}. Time: {clock(summary.duration_s)}. Cost: ${summary.cost_usd:.2f}."]
    for stage, before, after in summary.raises:
        said.append(f"It came near the ${before:.2f} expected and went on, with a limit of ${after:.2f}." if stage is None else
                    f"The {CAPPED.get(stage, 'stage')} came near its ${before:.2f} and went on, with a limit of ${after:.2f}.")
    return " ".join(said)


def _plain_body(ticket: Ticket, verdicts: crossing.Verdicts | None, summary: Summary, said: str,
                changes: Sequence[str], spec: str | None, why: Sequence[str], feedback: Sequence[tuple[int, str]],
                answered: str | None, pipeline: str | None, read: Parts) -> str:
    """The pull request's text with no word of the tool: totals in place of the table, the owner's feedback under
    plain headings, the summary as the author's notes, and no closing line."""
    parts = [*_open(read), ticket.body.rstrip(), acceptance(verdicts)]
    if pipeline is not None:
        parts.append(pipeline)
    parts.append(_cost_line(summary))
    if spec is not None:
        parts.append(spec)
    if feedback:
        parts += ["## Feedback", "\n\n".join(f"Round {number}.\n\n{text.strip(chr(10))}" for number, text in feedback)]
    if answered is not None:
        parts.append(answered)
    if why:
        parts += ["## Why this needs a person", "\n\n".join(why)]
    if changes:
        parts += ["## For the reviewer", "\n\n".join(changes)]
    parts += _notes(read)
    if said.strip():
        quoted = "\n".join(f"> {line}".rstrip() for line in said.strip().splitlines())
        parts += ["## Notes from the author", quoted]
    return "\n\n".join(parts) + "\n"


def body(ticket: Ticket, run_id: str, verdicts: crossing.Verdicts | None, summary: Summary, said: str,
         changes: Sequence[str] = (), spec: str | None = None, why: Sequence[str] = (),
         feedback: Sequence[tuple[int, str]] = (), answered: str | None = None, pipeline: str | None = None,
         read: Parts = Parts(), *, plain: bool = False) -> str:
    """The pull request's text. verdicts is None when no attempt was tested; why, when given, says in fixed words
    why the run needs a person; feedback is each later round's number and the owner's words, given as written, and
    answered a fixed sentence on what the last round did about it; pipeline the line on the pipeline run for it;
    read the paragraphs of the review of the change: a finding still open goes first of all, so that whoever merges
    cannot miss it.
    Of a scorecard only the verdicts and their counts are in it. plain gives the body with no word of the tool."""
    if plain:
        return _plain_body(ticket, verdicts, summary, said, changes, spec, why, feedback, answered, pipeline, read)
    parts = [*_open(read), ticket.body.rstrip()]
    if verdicts is not None:
        rows = "".join(f"| {ident} | {result} |\n" for ident, result in crossing.results(verdicts))
        parts += ["## Verdict", f"| Criterion | Result |\n|---|---|\n{rows}".rstrip()]
    if pipeline is not None:
        parts.append(pipeline)
    parts.append(_cost_line(summary))
    if spec is not None:
        parts.append(spec)
    if feedback:
        parts += ["## Feedback from the owner",
                  "\n\n".join(f"### Round {number}\n\n{text.strip(chr(10))}" for number, text in feedback)]
    if answered is not None:
        parts.append(answered)
    if why:
        parts += ["## Why this needs a person", "\n\n".join(why)]
    if changes:
        parts += ["## For the reviewer", "\n\n".join(changes)]
    parts += _notes(read)
    if said.strip():
        # Quoted, line by line, so that no heading of the worker's can pass for one of airlock's own.
        quoted = "\n".join(f"> {line}".rstrip() for line in said.strip().splitlines())
        parts += ["## Worker's summary (the worker's own words, not checked)", quoted]
    parts.append(f"Opened by airlock, run {run_id}. Review before merging.")
    return "\n\n".join(parts) + "\n"


def pipeline(ctx: Context, clone: Path, branch: str) -> str | None:
    """Make sure one pipeline has run for the commit that passed, once the pull request is open and ready (opening it
    may have started one): the line for the body, or None when the lane's forge starts none. The answer is kept in
    the ledger, so a resumed run does not ask again for the same commit."""
    if ctx.lane.repo.pipelines == "gate":
        return "\n\n".join(f"Pipeline: {url}" for url in gated(ctx, "passed")) or None
    commit = gitio.rev(clone, branch)
    found = next((event.body for event in ctx.ledger.events(ctx.run_id)
                  if event.kind == "pipeline" and event.body.get("commit") == commit), None)
    if found is None:
        found = ctx.services.forge.pipeline_for(ctx.lane.repo.name, branch, commit)
        if found is None:
            return None
        ctx.event("pipeline", {"commit": commit, **found})
    # Only airlock's own words: an address it did not make, or a reason not in its closed list, is not given.
    if ctx.services.forge.pipeline_address(ctx.lane.repo.name, found.get("url")):
        return f"Pipeline: {found['url']}"
    if found.get("url") is None and found.get("why") in forge.PIPELINE_WHY.values():
        # When GitLab could not be asked, opening the merge request may have started one: not known, not "not started".
        state = "not known" if found["why"] == forge.PIPELINE_WHY["unasked"] else "not started"
        return f"Pipeline: {state} ({found['why']})"
    return "Pipeline: not known (the reason is not known)"


def gated(ctx: Context, signal: str) -> list[str]:
    """pipelines: gate. The addresses of the last tested attempt's pipeline when its stage gave that signal, else
    none: on GitLab its one pipeline; on GitHub every run the push started when green, and the red runs when red.
    Only addresses airlock makes for the project are given, all or none; the gate starts no pipeline here."""
    tested = max((iteration for stage, iteration in ctx.signals if stage == "filter"), default=None)
    if tested is None or ctx.signals.get(("pipeline", tested)) != signal:
        return []
    output = ctx.outputs.get(("pipeline", tested), {})
    if ctx.lane.repo.forge == "github":
        urls = output.get("urls" if signal == "passed" else "red")
    else:
        urls = [output.get("url")]
    if not isinstance(urls, list) or not all(ctx.services.forge.pipeline_address(ctx.lane.repo.name, url)
                                             for url in urls):
        return []
    return urls


def ready(ctx: Context, clone: Path, branch: str, title: str, text: Callable[[str | None], str]) -> dict:
    """The pull request opened or found, ready, with text(None) as its body; then, when the lane's forge runs a
    pipeline for it, the body once more with the pipeline's line. That last rewrite failing does not fail the run:
    the ledger has the pipeline."""
    repo = ctx.lane.repo
    made = ctx.services.forge.pull_request(repo.name, branch, repo.base, title, text(None), draft=False)
    if (line := pipeline(ctx, clone, branch)) is not None:
        try:
            ctx.services.forge.pull_request(repo.name, branch, repo.base, title, text(line), draft=False)
        except (Fault, forge.ForgeError):
            ctx.event("pipeline_line", {"written": False})   # the body lacks the line; the pipeline event stands
    return made


def recorded(output: dict) -> crossing.Verdicts:
    """A recorded filter output as verdicts. One that cannot be read is the fault the implement stage gives for it,
    in the same fixed words, with the exception's type name only."""
    try:
        return crossing.from_filter(output)
    except Exception as exc:
        raise Fault("misconfigured", f"what the last iteration found cannot be read: {type(exc).__name__}") from None


def worker_said(path: Path) -> str:
    """The start of the worker's summary, as text, whatever bytes it holds."""
    try:
        with open(path, "rb") as file:
            return file.read(MAX_SUMMARY_BYTES).decode(errors="replace")
    except OSError:
        return ""


def run(ctx: Context, node: StageNode) -> tuple[str, dict]:
    ticket, prepared = ctx.ticket(), ctx.out("prepare")
    repo, branch = ctx.lane.repo, prepared["branch"]
    if branch == repo.base:
        raise Fault("misconfigured", "the ticket's branch is the base branch")
    last = max(iteration for stage, iteration in ctx.outputs if stage == "filter")
    # When the branch went back to an earlier attempt, that attempt is what is delivered and whose words are given.
    worked = ctx.outputs.get(("implement", ctx.outputs.get(("restore", last), {}).get("attempt", last)), {})
    kept = worked.get("summary")
    said = redacted(ctx, worker_said(Path(kept))) if kept else ""
    clone = Path(prepared["clone"])
    listed = changes(clone, prepared["base_commit"], gitio.rev(clone, branch), ctx.lane) + over_size(ctx)
    found = review.parts(ctx, bare=plain(ctx.lane))
    verdicts, summary = recorded(ctx.outputs[("filter", last)]), summarise(ctx.ledger.events(ctx.run_id))

    def text(line: str | None) -> str:
        return body(ticket, ctx.run_id, verdicts, summary, said, listed, specification(worked), feedback=ctx.feedback,
                    pipeline=line, read=found, plain=plain(ctx.lane))

    ctx.services.forge.push(clone, repo.name, branch)
    # After feedback the pull request is the one the run opened before: made ready, under its plain title.
    # Whether the project's own CI decided the pass: the report says when it did not. A local repo has no CI.
    waited = {} if repo.forge == "local" else {"waited_for_ci": repo.pipelines == "gate"}
    return "delivered", {**ready(ctx, clone, branch, f"{ticket.id}: {ticket.title}", text), "draft": False, **waited}
