"""The only place text for a worker is built. Everything a worker may be told is listed here:

- the ticket's body (and the spec folder, which the sandbox holds);
- the owner's feedback on the run, each round's as written, under a fixed heading that says it is the ticket owner's,
  and a fixed sentence that the specification may have changed. It is trusted as the ticket's body is;
- the owner's lessons, on a lane with `lessons`: the lessons file as the run took it at its start, under a fixed
  heading, after the ticket and before any feedback, in a ticket worker's first and repair prompts and to no reader,
  checker, explainer or saboteur. At most MAX_LESSONS_BYTES, and refused when it holds hidden-test detail (lessons.py).
  The owner agreed this by merging its design note, 2026-12-21-airlock-lessons-design.md, 21 December 2026;
- the verdict list: each gate criterion's id and "met" or "not met"; for each that is not met, how many of the hidden
  checks under it fail and how many there are; how many distinct checks fail in all under the gate's criteria, and
  the same total after the tested attempt before. Whole numbers only: no check's id, input or output. The gate holds
  the ticket's own criteria and those earlier tickets delivered (carry.py); each of the latter is followed by the fixed
  sentence CARRIED. The owner agreed this by merging its design note, 16 December 2026 (airlock-lab PR 59);
- "no new commit was found";
- "the build failed", with the end of the build log. The build sandbox never holds the hidden tests;
- "the commit was not taken because it changes CI workflows or actions", in fixed words chosen by the kind of forge;
- under pipelines: gate, after an attempt that met every criterion and whose pipeline failed: a fixed sentence saying so,
  each failed job's name and stage (the project's configuration), and the tail of each failed job's log. A log is
  read on the host as bytes, decoded with replacement, cleaned of escapes and control characters, cut to the lane's
  caps, and withheld whole when it holds the credential. Never a passed or skipped job's log, an artifact, or
  anything else GitLab says. The owner chose this, every failed job's log tail, on 11 December 2026. When the
  pipeline was a GitLab merged-results one, the fixed sentence MERGED_RESULT too, and nothing else about the target
  branch (the owner agreed this on 14 December 2026, issue 40);
- to a reader of an agreement lane, and to no build worker: the specification and one chunk's case inputs, which the
  reader's sandbox holds (the case inputs are hidden-test material: inputs only, never an expected result; the owner
  agreed this by name with the agreement lane's design, 11 December 2026), the lane's answer format, the fixed reader
  prompt (reader_prompt), and after the first round the fixed sentence SPEC_CHANGED_FOR_READERS. In a pool, the case
  inputs of each of its chunks, in a folder by chunk, and the fixed sentence POOLED_FOR_READERS (airlock-lab design
  note 2026-12-18-airlock-pooled-reading-design.md, merged 18 December 2026). Never the owner's feedback, another
  reader's answers, an earlier round's answers, or which cases disagreed;
- to the writer of an agreement lane's test cases, on a lane with `writer`, and to no reader or build worker: the
  specification, the shape of a case, the inputs of the cases that are there already, the ids of the criteria in the
  hidden tests' manifest and which of them need more cases, how many, and the fixed prompt (writer_prompt). Never the
  repository, a ticket, an answer, an agreed result, a hidden test, a scenario or the owner's feedback. What it writes
  is inputs, each with the ids of the criteria it tries. They are checked on the host and given names of the host's
  own, and a reader is handed the inputs alone, as it is handed any case. Agreed by the owner by name,
  2 January 2027;
- to the explainer of a handed-back agreement run, and to no reader or build worker: the specification, the answer
  format, the inputs of at most EXPLAIN_MAX_CASES cases that did not agree, each reader's answer, undecided
  paragraph or refusal reason for those cases with the readers named by number and never by model, and the fixed
  explainer prompt (explainer_prompt). The readers' answers reach no other model; the owner agreed by name that they
  cross to the explainer, 12 December 2026. Never an agreed case, an earlier round, the owner's feedback or a hidden
  test. What the explainer writes goes to the owner on the host and to no worker, reader, notification or export;
- to the checker of a chunk agreed on an older specification, and to no reader or build worker: the specification as
  it is now, one chunk's case inputs (as a reader is handed them), the change to the specification as a unified diff
  of its files made on the host, and the fixed checker prompt (recheck_prompt). When the answer format has changed
  since the chunk was agreed, also a list, made on the host, of what changed in it, the format as it is now (which a
  reader is handed)
  and one more fixed paragraph (agreed by the owner, 28 December 2026). Never an answer, an agreed result, a
  hidden test, the owner's feedback or which reader said what. When a map of marks picked the cases, they may come from
  several chunks agreed on one older specification, and the checker is told nothing of the map: not that there is
  one, not a mark, nor how the cases were picked (agreed by the owner with airlock-lab design note
  2027-01-01-airlock-map-of-marks-design.md, merged 2 January 2027). What it writes is a list of case ids, checked on
  the host against those it was handed and given to no model. Agreed by the owner with airlock-lab design note
  2026-12-14-airlock-recheck-touched-cases-design.md, merged 14 December 2026;
- to a saboteur, on a lane with `sabotage`, after an attempt met its gate and before it is delivered, and to no
  reader or ticket worker: the repository at the attempt's commit, the specification and the build, as a ticket's
  worker has them, one gate criterion's id and the fixed sabotage prompt (sabotage_prompt), which asks for the
  smallest change after which that criterion is no longer met. Never the ticket, a hidden test, a scenario, an
  answer, a scorecard or an earlier sabotage result. What it commits is built and tested in sandboxes, kept only in
  the run's own clone and never pushed; what is kept is caught or escaped, and for an escape the diff as text in the
  run's folder on the host. Agreed by the owner with airlock-lab design note 2026-12-18-airlock-saboteur-design.md,
  merged 18 December 2026 ("as long as its only a report back and nothing is kept");
- to the drafter, on a lane with `lessons`, after a run has ended and to no worker or reader: what has happened on two
  or more of the lane's tickets, and for the runs it happened in the worker's closing summaries, the words above as
  their workers were given them (told), what became of each finding a reviewer sent back (raised.run_lines) and the
  owner's feedback; the lessons as they are; and the fixed prompt
  (drafter_prompt). Never a hidden test, a scorecard, the specification, the repository or a trajectory. What it
  writes waits on the host for the owner and reaches no worker unless the owner copies it into the lessons file. Agreed
  by the owner with the same design note;
- when the branch ends in work that a limit cut short, the fixed sentence UNFINISHED. It names no limit and no money, and
  nothing that the earlier worker said goes with it. Agreed by the owner, by name, with airlock-lab design note
  2026-12-31-airlock-keep-work-over-budget-design.md, merged 31 December 2026;
- on a lane that refuses words (footprint words or criteria): "the commit was not taken because" a place in it holds
  a word, in fixed words, naming the word (the owner's, or a criterion id the worker wrote) and the place (the commit
  message, an added path, or a line of an added file, by its plain path and number), or saying it could not be
  checked; and, in the brief, the one fixed sentence contract.NAMING. The list itself never crosses;
- on a lane with `protected` paths: "the commit was not taken because it changes" a path the lane protects, in fixed
  words, naming the path the worker's own commit changed (never the lane's list); agreed by the owner with the
  backlog of 13 December 2026, airlock-lab design note 2026-12-14-airlock-protected-paths-design.md;
- on a lane with `quality.guidelines`: where the project's guidelines for its code are in the repository, and to follow
  them, in the fixed sentence contract.GUIDELINES;
- on a lane with `quality.size`, only after an attempt that met every criterion and, under pipelines:
  gate, passed the project's CI: the fixed words SIZE_OVER and SIZE_ASK, with the path of each file that is over the
  lane's limit and that the worker's own commits made longer, how many lines it has, and the limit. This and the line
  above were agreed by the owner with airlock-lab design note 2026-12-26-airlock-code-quality-design.md, merged 28
  December 2026, which said once in a run; since 30 December 2026, by the note named next, until the file is within it;
- on a lane with `quality.review` that can send work back (`send_back` is not none), after such an attempt that the
  reviewer read and found something new in: the fixed words REVIEW_FAULT and REVIEW_ASK (and REVIEW_BOTH, when a file's
  length goes back in the same round), and at most MOST_SENT findings at or above the lane's risk, the highest first:
  each one's file, line and risk, its kind or question in the fixed words of FAULT or QUESTIONS, and the reviewer's own
  sentences on what is wrong, why, and for a fault when it shows. **These are one model's words told to another.** They
  come from the reviewer's file as review.py cleaned it: one line each, at most 500 characters, no link, no mention, no
  refused word, and nothing at all of a file that holds the credential. The reviewer never had a hidden test, a
  scenario, an answer, a scorecard or a sabotage result (below), so none can be in them. Never how many findings there
  were, one below the lane's risk, or one the worker disputed before. Of what the reading of the whole project found,
  only a fault the ticket brought in: one in a line the ticket changed, or one whose `cause`, as the reviewer names it, is
  such a line, which the host has checked. The cause itself never crosses. Agreed by the owner, by name, with airlock-lab
  design notes 2026-12-30-airlock-review-sends-faults-back-design.md and, for a fault with a cause,
  2026-12-30-airlock-review-finds-what-a-change-broke-design.md, both merged 30 December 2026;
- to the reviewer, on a lane with `quality.review`, and to no worker or reader: the repository at the commit that
  passed, with its history, the ticket's body, the specification, and a fixed prompt (review_prompt) that names the
  base commit and the guidelines file. For the reading of the whole project (review_whole_prompt), the same. Never a hidden test, a
  scenario, an answer, a scorecard, a sabotage result, the worker's summary or its conversation. From a ticket's second
  review on, also the findings that were sent back before, in its own words as they were kept, each with one of the
  fixed sentences EARLIER: the code was changed since, or it was left. What it writes is for the owner, on the host and
  in the pull request, and what of it reaches a worker is the line above. Agreed by the owner with the notes of 26 and
  30 December;
- the name of the branch the worker works on, checked out in its sandbox: ticket/<run id>, or the lane's footprint
  branch template filled in with the ticket's id, the run id or the run's number for the ticket;
- the project contract's brief (contract.brief): the lane's build command, built folder, size cap, package hosts, lock file path and image definition paths, which are the owner's, and the names and paths of the hidden tests' entry points, checked plain by tickets.entry_points.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .lanes import PipelineLog

PROMPTS = Path(__file__).parent / "prompts"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
WORDS = ("met", "not met")
MAX_COUNT = 1_000_000
MAX_TAIL_BYTES = 16_000
MARKER = re.compile(r"@(TICKET|BUILD|RESULT|CONTRACT|FEEDBACK|LESSONS)@")
MAX_FEEDBACK_BYTES = 16_000
MAX_LESSONS_BYTES = 4096   # smaller than feedback's: every worker of the lane is given them
SPEC_CHANGED = "The specification may have changed since the last attempt: read it again where the feedback points."
NOTHING_BEFORE = "Nothing is known about the last attempt."
UNFINISHED = ("The last attempt was stopped before it was finished. Its unfinished work is on this branch, and may not build: "
              "read it first, keep what is good, and finish the ticket.")
CARRIED = "Met by earlier work: keep it met."
SPEC_CHANGED_FOR_READERS = ("The specification may have changed since it was last read. Read it afresh, and answer "
                            "every case again.")
FORMAT_CHANGED_FOR_CHECKERS = (
    "The form a result is written in has changed too. What changed in it is listed in the "
    "files at /sandbox/format-change, to be read as whole, part by part: each place that changed, and under it, set in, "
    "what changed there. Something new is given there by its fields alone, with a ? after a field it need not have; "
    "the form as it is now is at /sandbox/answer.schema.json, as JSON Schema. An earlier result was written in the "
    "older form. Where the form has a field it did not have before, or a field that has changed, find what the "
    "specification says of it, and list every case whose result should now hold it or hold it differently.")
POOLED_FOR_READERS = ("The cases are in folders by chunk; answer every case in every folder, the case in "
                      "/sandbox/cases/<chunk>/<case id> at /sandbox/answers/<chunk>/<case id>.json.")


def whole(value: object) -> bool:
    """A whole number that may cross: from 0 to MAX_COUNT, and never a bool or a float."""
    return type(value) is int and 0 <= value <= MAX_COUNT


@dataclass(frozen=True)
class Verdicts:
    items: tuple[tuple[str, str], ...]
    # Only from a filter that counted: (failing, checks) for each item, in its order; the checks failing in all under
    # the gate's criteria; and that total after the tested attempt before, when there was one that was counted.
    counts: tuple[tuple[int, int], ...] | None = None
    failing_all: int | None = None
    before: int | None = None
    # Only from a filter of a run that carried criteria: for each item, in its order, whether an earlier ticket
    # delivered it. The worker is told so in fixed words.
    carried: tuple[bool, ...] | None = None

    def __post_init__(self) -> None:
        if self.carried is not None and (not isinstance(self.carried, tuple) or len(self.carried) != len(self.items)
                                         or not all(type(each) is bool for each in self.carried)):
            raise ValueError("there is one carried mark for each verdict, true or false")
        for ident, word in self.items:
            if not isinstance(ident, str) or not NAME.fullmatch(ident) or word not in WORDS:
                raise ValueError("a verdict is a criterion id and met or not met")
        if self.counts is None:
            if self.failing_all is not None or self.before is not None:
                raise ValueError("a total comes only with the counts it is the total of")
            return
        if not isinstance(self.counts, tuple) or len(self.counts) != len(self.items):
            raise ValueError("there is one pair of counts for each verdict")
        for pair in self.counts:
            if not (isinstance(pair, tuple) and len(pair) == 2 and whole(pair[0]) and whole(pair[1])
                    and pair[0] <= pair[1]):
                raise ValueError("counts are two whole numbers, failing and checks, with failing no more than checks")
        if not whole(self.failing_all) or (self.before is not None and not whole(self.before)):
            raise ValueError("a total is a whole number")


@dataclass(frozen=True)
class NoCommit:
    pass


@dataclass(frozen=True)
class BuildFailed:
    log_tail: str


@dataclass(frozen=True)
class Refused:
    """The commit changed CI workflows and was not taken. The kind of forge chooses the fixed words; nothing read
    from the forge is in them."""
    forge: Literal["github", "gitlab"] = "github"


@dataclass(frozen=True)
class WordRefused:
    """The commit holds a word the lane refuses and was not taken. word is None when the commit could not be
    checked. where is the place: ("message",), ("path", path) or ("line", path, number); a path that is not plain
    is given as None."""
    word: str | None
    where: tuple | None

    def __post_init__(self) -> None:
        if self.word is not None and not (isinstance(self.word, str) and 1 <= len(self.word) <= 64
                                          and self.word.isprintable()):
            raise ValueError("a refused word is plain text of at most 64 characters")


def _plain_path(value: object) -> str | None:
    """A path as it may be shown: printable, at most 200 characters, with no backtick; otherwise None."""
    if isinstance(value, str) and 0 < len(value) <= 200 and value.isprintable() and "`" not in value:
        return value
    return None


def _word_refused(output: Mapping[str, object]) -> WordRefused:
    word, where = output.get("word"), output.get("where")
    if word is None:
        return WordRefused(None, None)
    if not isinstance(where, dict):
        raise ValueError("a refused word has a place")
    kind = where.get("kind")
    if kind == "message":
        return WordRefused(word, ("message",))   # type: ignore[arg-type]
    if kind == "path":
        return WordRefused(word, ("path", _plain_path(where.get("path"))))   # type: ignore[arg-type]
    if kind == "line" and whole(where.get("line")):
        return WordRefused(word, ("line", _plain_path(where.get("path")), where["line"]))   # type: ignore[arg-type]
    raise ValueError("a refused word's place cannot be read")


PIPELINE_FAILED = ("Every acceptance criterion was met, but the project's own pipeline failed for your last commit. "
                   "The work is not done until it passes. These jobs failed:")
MERGED_RESULT = ("This pipeline tested your branch merged with the target branch as it is now, so a failure may come "
                 "from changes made there since your branch began.")
JOB_LINE = 100            # the most characters of a job's name or stage that cross
MAX_PIPELINE_BYTES = 256 * 1024   # the most log text that can cross from one pipeline, whatever a lane says
SAID = {"whole": "", "cut": "Its log was cut: these are its last lines.",
        "withheld": "Its log is not shown.", "over": "Its log is not shown: the logs above use all the room there is.",
        "unread": "Its log could not be read."}
ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
SECTION = re.compile(r"section_(?:start|end):[0-9]+:[A-Za-z0-9_.-]+(?:\[[^\]\n]*\])?\r?")
# GitHub's own marks on a job's log: the time at the start of each line, then its workflow commands' markers.
GITHUB_STAMP = re.compile(r"^\ufeff?[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z ?",
                          re.MULTILINE)
GITHUB_MARK = re.compile(r"^(?:##\[[a-z-]+\]|\[command\])", re.MULTILINE)


@dataclass(frozen=True)
class JobLog:
    """One failed job as it crosses: its name and stage (on GitHub, its workflow), its log's tail or None, which
    fixed words go with it, and on GitHub the name of its first failed step, when GitHub names one."""
    name: str
    stage: str
    log: str | None
    said: Literal["whole", "cut", "withheld", "over", "unread"]
    step: str | None = None

    def __post_init__(self) -> None:
        for text in (self.name, self.stage) + (() if self.step is None else (self.step,)):
            if not (isinstance(text, str) and 0 < len(text) <= JOB_LINE and "`" not in text
                    and all(unicodedata.category(char) != "Cc" for char in text)):
                raise ValueError("a job's name and stage are one plain line")
        if self.said not in SAID or (self.log is None) != (self.said in ("withheld", "over", "unread")):
            raise ValueError("a job's log is shown whole or cut, or not at all with a reason")
        if self.log is not None and (not isinstance(self.log, str) or _plain(self.log) != self.log):
            raise ValueError("a job's log has no control character but newline and tab")


@dataclass(frozen=True)
class PipelineFailed:
    """Every criterion was met and the project's pipeline failed: its failed jobs, in the pipeline's order. On GitHub
    the pipeline is every workflow run the push started, and the jobs are in run order, then job order."""
    jobs: tuple[JobLog, ...]
    forge: Literal["gitlab", "github"] = "gitlab"
    merged: bool = False   # GitLab only: a merged-results pipeline, which tested the branch merged with its target

    def __post_init__(self) -> None:
        if not all(isinstance(job, JobLog) for job in self.jobs):
            raise ValueError("a failed pipeline is a list of jobs")
        if self.merged is not False and (self.merged is not True or self.forge != "gitlab"):
            raise ValueError("only a GitLab pipeline is a merged-results one")
        if self.forge not in ("gitlab", "github") or (self.forge == "gitlab" and any(job.step for job in self.jobs)):
            raise ValueError("a failed pipeline is GitLab's or GitHub's; only GitHub names a failed step")
        if sum(len(job.log.encode()) for job in self.jobs if job.log) > MAX_PIPELINE_BYTES:
            raise ValueError("more log text than can cross")

    def listed(self) -> list[dict]:
        """As the pipeline stage records it."""
        return [{"name": job.name, "stage": job.stage, "log": job.log, "said": job.said,
                 **({"step": job.step} if self.forge == "github" else {})} for job in self.jobs]


@dataclass(frozen=True)
class ProtectedRefused:
    """The commit changes a path the lane protects and was not taken. path is the path it changed, as it may be
    shown, or None when it is not plain."""
    path: str | None


SIZE_OVER = ("Every acceptance criterion is met. These files are now longer than this project allows, and your work made "
             "them longer:")
SIZE_ASK = ("Split what you added, or the file, by what its parts do, so that each file is within the limit. Do not change "
            "what the program does, and do not only squeeze the text onto fewer lines. Then commit.")


@dataclass(frozen=True)
class SizeOver:
    """Every criterion was met, and files the attempt made longer are over the lane's limit: each one's path, or None
    when it is not plain, and its lines."""
    files: tuple[tuple[str | None, int], ...]
    limit: int

    def __post_init__(self) -> None:
        if not self.files or not whole(self.limit):
            raise ValueError("a size limit that is broken names its files and the limit")
        if not all((path is None or _plain_path(path) == path) and whole(lines) for path, lines in self.files):
            raise ValueError("a file over the limit is a plain path and a whole number of lines")


def _size_over(output: Mapping[str, object]) -> SizeOver:
    listed = output.get("files")
    if not isinstance(listed, list) or not all(isinstance(each, dict) for each in listed):
        raise ValueError("the size output has no files")
    return SizeOver(tuple((_plain_path(each.get("path")), each.get("lines")) for each in listed),
                    output.get("limit"))  # type: ignore[arg-type]


MOST_SENT = 5
MAX_SENTENCES = 500   # characters of each of a finding's texts, as review.py cuts them
FAULT = "fault"       # what a finding that the code does the wrong thing goes by
REVIEW_FAULT = ("Every acceptance criterion is met. A reviewer then read your change, and thinks that these things in it are "
                "wrong or should be put right. The reviewer may be mistaken:")
REVIEW_ASK = ("Check each one in the code, against the ticket and the specification. If it is real, put it right, keep every "
              "criterion met, and commit. If it is not, leave that code as it is and say why in your summary. If none of "
              "them is real, commit nothing.")
REVIEW_BOTH = ("What follows is apart from the length of those files: to put it right, what the program does may have to "
               "change.")


@dataclass(frozen=True)
class SentFinding:
    """One of the reviewer's findings as it crosses. The words are the reviewer's, cleaned by review.py; this holds
    them to one line and a length again."""
    file: str
    line: int
    risk: str
    about: str               # FAULT, or the few fixed words of the finding's question
    what: str
    why: str
    shows: str | None = None

    def __post_init__(self) -> None:
        if _plain_path(self.file) != self.file or not whole(self.line) or self.risk not in ("high", "medium", "low"):
            raise ValueError("a finding has a plain path, a line and a risk")
        if self.about != FAULT and self.about not in [short for short, _ in QUESTIONS]:
            raise ValueError("a finding is a fault or answers one of the questions")
        for text in (self.what, self.why) + (() if self.shows is None else (self.shows,)):
            if not isinstance(text, str) or not 0 < len(text) <= 2 * MAX_SENTENCES or any(   # room for what is put in
                    unicodedata.category(char)[0] == "C" or char in "\u2028\u2029" for char in text):
                raise ValueError("a finding's words are one plain line")


@dataclass(frozen=True)
class SentBack:
    """Every criterion was met, and the reviewer found things to put right; with them the size limit, when the same
    attempt broke that too."""
    findings: tuple[SentFinding, ...]
    size: SizeOver | None = None

    def __post_init__(self) -> None:
        if not 0 < len(self.findings) <= MOST_SENT or not all(isinstance(each, SentFinding) for each in self.findings):
            raise ValueError(f"what goes back is from 1 to {MOST_SENT} findings")


def _unmentioned(text: str) -> str:
    """No @ that begins a name: a worker may copy the words into a commit message."""
    return re.sub(r"@(?=\S)", "@ ", text)


def _sent_back(output: Mapping[str, object], size: SizeOver | None) -> SentBack:
    listed = output.get("sent")
    if not isinstance(listed, list) or not all(isinstance(each, dict) for each in listed):
        raise ValueError("the review output has nothing that was sent back")
    found = []
    for each in listed:
        fault = each.get("kind") == FAULT
        found.append(SentFinding(each["file"], each["line"], each["risk"],
                                 FAULT if fault else QUESTIONS[each["question"] - 1][0], _unmentioned(each["what"]),
                                 _unmentioned(each["why"]), _unmentioned(each["shows"]) if fault else None))
    return SentBack(tuple(found), size)


Crossed = (Verdicts | NoCommit | BuildFailed | Refused | PipelineFailed | WordRefused | ProtectedRefused | SizeOver
           | SentBack)


def _job_line(text: str) -> str:
    """A job's name or stage as it crosses: one line, no escapes or control characters, no backtick."""
    text = ESCAPE.sub("", text)
    text = "".join(" " if char in "\n\t" else char for char in _plain(text.replace("\r\n", "\n")))
    return " ".join(text.replace("`", "'").split())[:JOB_LINE] or "(unnamed)"


def _clean_log(data: bytes, forge: str = "gitlab") -> str:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if forge == "github":
        text = GITHUB_MARK.sub("", GITHUB_STAMP.sub("", text))
    return _plain(ESCAPE.sub("", SECTION.sub("", text)))


def _cut(text: str, caps: PipelineLog, whole: bool) -> tuple[str, bool]:
    """The last lines of text within the caps, cut at a line where it can be and never inside a character. When
    the text was read from the middle of a log, its first line is a part of one and never crosses."""
    lines = text.splitlines(keepends=True)
    cut = not whole
    if not whole and lines:
        lines = lines[1:]
    if len(lines) > caps.lines:
        lines, cut = lines[-caps.lines:], True
    limit = caps.job_kb * 1024
    while lines and sum(len(line.encode()) for line in lines) > limit:
        if len(lines) == 1:
            data = lines[0].encode()[-limit:]
            start = 0
            while start < len(data) and 0x80 <= data[start] < 0xC0:
                start += 1
            lines = [data[start:].decode()]
        else:
            lines = lines[1:]
        cut = True
    return "".join(lines), cut


def pipeline_failed(jobs: Sequence[tuple], caps: PipelineLog, redact: Callable[[bytes], bytes], *,
                    forge: Literal["gitlab", "github"] = "gitlab") -> PipelineFailed:
    """What crosses from a red pipeline. Each job is (name, stage, the tail of its log as bytes or None when it could
    not be read[, whether that tail is the whole log[, its failed step's name or None, GitHub only]]). On GitHub the
    stage is the job's workflow. redact is the session's: a log it would change holds the credential and is withheld
    whole."""
    room = min(caps.total_kb * 1024, MAX_PIPELINE_BYTES)
    crossed = []
    for name, stage, data, *rest in jobs:
        whole = rest[0] if rest else True
        step = _job_line(rest[1]) if len(rest) > 1 and rest[1] is not None and forge == "github" else None
        name, stage = _job_line(name), _job_line(stage)
        if data is None:
            crossed.append(JobLog(name, stage, None, "unread", step))
            continue
        text = _clean_log(data, forge)
        if redact(data) != data or redact(text.encode()) != text.encode():
            crossed.append(JobLog(name, stage, None, "withheld", step))
            continue
        text, cut = _cut(text, caps, whole)
        size = len(text.encode())
        if size > room:
            crossed.append(JobLog(name, stage, None, "over", step))
            continue
        room -= size
        crossed.append(JobLog(name, stage, text, "cut" if cut else "whole", step))
    return PipelineFailed(tuple(crossed), forge)


def from_pipeline(output: Mapping[str, object], forge: str = "gitlab") -> PipelineFailed:
    """A pipeline stage's output as what crosses, for the lane's kind of forge. Only each job's name, stage, log, word
    and failed step are taken, and on GitLab whether the pipeline's kind is merged_result; an output recorded before
    failed steps or kinds were has none."""
    listed = output.get("jobs")
    if not isinstance(listed, list) or not all(isinstance(each, dict) for each in listed):
        raise ValueError("the pipeline output has no jobs")
    return PipelineFailed(tuple(JobLog(each.get("name"), each.get("stage"), each.get("log"), each.get("said"),
                                       each.get("step")) for each in listed),  # type: ignore[arg-type]
                          "github" if forge == "github" else "gitlab",
                          forge != "github" and output.get("kind") == "merged_result")


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks in text, so the text cannot end its block."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _pipeline_said(crossed: PipelineFailed) -> str:
    text = PIPELINE_FAILED + "\n"
    if crossed.merged:
        text = f"{PIPELINE_FAILED}\n\n{MERGED_RESULT}\n"
    if not crossed.jobs:
        return text + ("\nGitHub listed no failed job.\n" if crossed.forge == "github" else
                       "\nGitLab listed no failed job.\n")
    for job in crossed.jobs:
        if crossed.forge == "github":
            step = f", failed step `{job.step}`" if job.step is not None else ""
            text += f"\n- `{job.name}` (workflow `{job.stage}`{step})\n\n"
        else:
            text += f"\n- `{job.name}` (stage `{job.stage}`)\n\n"
        if job.log is None:
            text += SAID[job.said] + "\n"
            continue
        if job.said == "cut":
            text += SAID["cut"] + "\n\n"
        log = job.log if job.log.endswith("\n") or not job.log else job.log + "\n"
        fence = _fence(log)
        text += f"{fence}\n{log}{fence}\n"
    return text


def _feedback_problem(text: str) -> str | None:
    if not text.strip():
        return "it is empty"
    if len(text.encode()) > MAX_FEEDBACK_BYTES:
        return f"it is over {MAX_FEEDBACK_BYTES:,} bytes"
    if any(char not in "\n\t" and unicodedata.category(char) == "Cc" for char in text):
        return "it holds a control character other than newline and tab"
    return None


def feedback_text(data: bytes) -> str:
    """The owner's feedback as it may cross: UTF-8 text, not empty, at most MAX_FEEDBACK_BYTES, with no control
    character but newline and tab; a Windows line ending comes back as a newline. Raises ValueError saying, in fixed
    words, what is wrong."""
    if len(data) > MAX_FEEDBACK_BYTES:
        raise ValueError(f"the feedback cannot be used: it is over {MAX_FEEDBACK_BYTES:,} bytes")
    try:
        # A Windows line ending is a newline; a carriage return anywhere else is still a control character.
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise ValueError("the feedback cannot be used: it is not UTF-8 text") from None
    if (problem := _feedback_problem(text)) is not None:
        raise ValueError(f"the feedback cannot be used: {problem}")
    return text


@dataclass(frozen=True)
class Feedback:
    """The number of each later round the owner wrote for, and the text, in order. A round that only gave the ticket more
    to spend has none, so a number may be missing."""
    rounds: tuple[tuple[int, str], ...]

    def __post_init__(self) -> None:
        before = 1
        for number, text in self.rounds:
            if type(number) is not int or number <= before or not isinstance(text, str) or _feedback_problem(text):
                raise ValueError("feedback is the plain text of rounds after the first, in order")
            before = number


def plain_utf8(data: bytes) -> str:
    """Text by feedback's rules but its size: UTF-8, a Windows line ending taken as a newline, and no control
    character but newline and tab. Raises ValueError saying, in fixed words, what is wrong."""
    try:
        text = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise ValueError("it is not UTF-8 text") from None
    if any(char not in "\n\t" and unicodedata.category(char) == "Cc" for char in text):
        raise ValueError("it holds a control character other than newline and tab")
    return text


def lessons_text(data: bytes) -> str | None:
    """The owner's lessons as they may cross, or None when there is nothing in them. Raises ValueError saying, in
    fixed words, what is wrong."""
    if len(data) > MAX_LESSONS_BYTES:
        raise ValueError(f"it is over {MAX_LESSONS_BYTES:,} bytes")
    text = plain_utf8(data)
    return text if text.strip() else None


def verdicts(gate: Sequence[str], criteria: Mapping[str, object]) -> Verdicts:
    """Each gate criterion, met or not met. Takes a scorecard's criteria map and nothing else from it."""
    return Verdicts(tuple((each, "met" if criteria.get(each) == "met" else "not met") for each in gate))


def _end(data: bytes) -> bytes:
    """The last MAX_TAIL_BYTES of data, without a character cut in half at the front."""
    if len(data) <= MAX_TAIL_BYTES:
        return data
    data = data[-MAX_TAIL_BYTES:]
    start = 0
    while start < len(data) and 0x80 <= data[start] < 0xC0:
        start += 1
    return data[start:]


def tail(path: Path, lines: int = 100) -> str:
    """The last lines of a log, and never more than MAX_TAIL_BYTES; only the end of the file is read."""
    try:
        with open(path, "rb") as file:
            file.seek(0, 2)
            file.seek(max(0, file.tell() - MAX_TAIL_BYTES))
            data = file.read()
    except OSError:
        return "(the build log is missing)\n"
    text = _plain(_end(data).decode(errors="ignore"))
    text = "".join(text.splitlines(keepends=True)[-lines:]) if lines > 0 else ""
    return _end(text.encode()).decode(errors="ignore")


def _plain(text: str) -> str:
    """Text with every control character gone but newline and tab: a NUL can never reach a command line, and a
    terminal's escapes never reach a worker. A carriage return ending a line goes with the rest."""
    return "".join(char for char in text if char in "\n\t" or unicodedata.category(char) != "Cc")


def results(crossed: Verdicts) -> tuple[tuple[str, str], ...]:
    """Each criterion's id and what is said of it: met, not met, or not met with its counts."""
    said = []
    for n, (ident, word) in enumerate(crossed.items):
        if crossed.counts is not None and word == "not met":
            failing, checks = crossed.counts[n]
            word += f" ({failing} of {checks} check{'' if checks == 1 else 's'} fail{'s' if failing == 1 else ''})"
        said.append((ident, word))
    return tuple(said)


def _said(crossed: Crossed) -> str:
    if isinstance(crossed, PipelineFailed):
        return _pipeline_said(crossed)
    if isinstance(crossed, Verdicts):
        marks = crossed.carried or (False,) * len(crossed.items)
        text = "".join(f"- {ident}: {word}{f'. {CARRIED}' if mark else ''}\n"
                       for (ident, word), mark in zip(results(crossed), marks))
        if crossed.failing_all is None:
            return text
        total = crossed.failing_all
        text += (f"\nIn all, {total} check{' fails' if total == 1 else 's fail'} under these criteria. "
                 "One check can count under more than one criterion.\n")
        if crossed.before is not None:
            text += f"After the attempt before this one, {crossed.before} failed.\n"
        return text
    if isinstance(crossed, SizeOver):
        files = "".join(f"- {f'`{path}`' if path else 'a file'}: {lines} lines; the limit is {crossed.limit}\n"
                        for path, lines in crossed.files)
        return f"{SIZE_OVER}\n\n{files}\n{SIZE_ASK}\n"
    if isinstance(crossed, SentBack):
        listed = "".join(f"- `{each.file}`, line {each.line} ({each.about}, {each.risk} risk): {each.what} {each.why}"
                         + (f" When it shows: {each.shows}" if each.shows is not None else "") + "\n"
                         for each in crossed.findings)
        before = f"{_said(crossed.size)}\n{REVIEW_BOTH}\n\n" if crossed.size is not None else ""
        return f"{before}{REVIEW_FAULT}\n\n{listed}\n{REVIEW_ASK}\n"
    if isinstance(crossed, NoCommit):
        return "No new commit was found on the branch. Only committed work is tested.\n"
    if isinstance(crossed, WordRefused):
        if crossed.word is None or crossed.where is None:
            return "Your last commit was not taken, because it could not be checked. Commit again.\n"
        if crossed.where[0] == "message":
            return (f"Your last commit was not taken, because a commit message holds \"{crossed.word}\", which may "
                    "not be in one. Rewrite that commit so its message does not hold it (a commit on top does not "
                    "change it), and commit again.\n")
        elif crossed.where[0] == "path":
            place = f"the path `{crossed.where[1]}`" if crossed.where[1] else "the path of an added file"
        else:
            place = (f"line {crossed.where[2]} of `{crossed.where[1]}`" if crossed.where[1]
                     else f"line {crossed.where[2]} of an added file")
        return (f"Your last commit was not taken, because {place} holds \"{crossed.word}\", which may not be "
                "committed. Take it out and commit again.\n")
    if isinstance(crossed, ProtectedRefused):
        place = f"`{crossed.path}`" if crossed.path else "a file"
        return (f"Your last commit was not taken, because it changes {place}, which this lane protects: the "
                "project's own checks and build depend on it, and a worker may not change them. Undo that change "
                "and commit again.\n")
    if isinstance(crossed, Refused) and crossed.forge == "gitlab":
        return ("Your last commit was not taken, because it changes the project's CI configuration (`.gitlab-ci.yml`, "
                "the project's own configuration file, or a file either includes). A worker may not change CI "
                "configuration. Undo those changes and commit again.\n")
    if isinstance(crossed, Refused):
        return ("Your last commit was not taken, because it changes files under `.github/workflows/` or "
                "`.github/actions/`. A worker may not change CI workflows or actions. Undo those changes and "
                "commit again.\n")
    return f"The build failed. The last lines of the build log:\n\n```\n{crossed.log_tail.rstrip()}\n```\n"


def told(crossed: Crossed) -> str:
    """What a worker was told of an attempt, in the words its prompt gave: for the drafter of lessons."""
    return _said(crossed)


def _lessons(text: str) -> str:
    """The lessons block, ending in a blank line, or nothing when there are none."""
    kept = text.strip("\n")
    return f"## Lessons from earlier work on this project\n\n{kept}\n\n" if kept.strip() else ""


def _owner(feedback: Feedback | None) -> str:
    """The feedback block, ending in a blank line, or nothing when there is none."""
    if feedback is None or not feedback.rounds:
        return ""
    rounds = "".join(f"### Round {number}\n\n{text.rstrip(chr(10))}\n\n" for number, text in feedback.rounds)
    return f"## Feedback from the ticket's owner\n\n{rounds}{SPEC_CHANGED}\n\n"


def _fill(template: str, ticket_body: str, build_command: str, result: str = "", contract: str = "",
          feedback: str = "", lessons: str = "") -> str:
    values = {"TICKET": ticket_body.rstrip("\n"), "BUILD": build_command, "RESULT": result.rstrip("\n"),
              "CONTRACT": contract.rstrip("\n"), "FEEDBACK": feedback, "LESSONS": _lessons(lessons)}
    # One pass over the template, so text that was put in is never taken for a marker.
    return MARKER.sub(lambda found: values[found.group(1)], (PROMPTS / template).read_text())


def first_prompt(ticket_body: str, build_command: str, contract: str = "", lessons: str = "") -> str:
    return _fill("implement.md", ticket_body, build_command, contract=contract, lessons=lessons)


def reader_prompt(round_: int, pooled: bool = False) -> str:
    """What a reader of an agreement lane is told: fixed words, the same for every reader and every case, in a round
    after the first one fixed sentence more, and in a pool another. Nothing of the lane, the cases or the format is
    put in: the reader reads them from its sandbox."""
    if type(round_) is not int or round_ < 1:
        raise ValueError("a round is a whole number from 1")
    changed = SPEC_CHANGED_FOR_READERS + "\n\n" if round_ > 1 else ""
    text = re.sub("@CHANGED@", lambda found: changed, (PROMPTS / "read.md").read_text(), count=1)
    return text.rstrip("\n") + "\n\n" + POOLED_FOR_READERS + "\n" if pooled else text


EXPLAIN_MAX_CASES = 50


def writer_prompt() -> str:
    """What the writer of an agreement lane's cases is told: fixed words, the same every time. Nothing of the lane,
    the cases or the criteria is put in: it reads them from its sandbox."""
    return (PROMPTS / "write_cases.md").read_text()


def explainer_prompt() -> str:
    """What the explainer of a handed-back agreement run is told: fixed words, the same every time. Nothing of the
    lane, the cases or the readers is put in: it reads them from its sandbox."""
    return (PROMPTS / "explain.md").read_text()


def recheck_prompt(format_changed: bool = False) -> str:
    """What the checker of a chunk agreed on an older spec is told: fixed words, the same every time, and one fixed
    paragraph more when the answer format has changed too. Nothing of the lane, the cases or the change is put in: it
    reads them from its sandbox."""
    text = (PROMPTS / "recheck.md").read_text()
    return text.rstrip("\n") + "\n\n" + FORMAT_CHANGED_FOR_CHECKERS + "\n" if format_changed else text


def drafter_prompt() -> str:
    """What the drafter of lessons is told: fixed words, the same every time. It reads the rest from its sandbox."""
    return (PROMPTS / "draft_lessons.md").read_text()


def sabotage_prompt(criterion: str, build_command: str) -> str:
    """What a saboteur is told: fixed words, one criterion's id and the lane's build command. Nothing of the ticket,
    the hidden tests or what any run found is put in: it reads the specification from its sandbox."""
    if not NAME.fullmatch(criterion):
        raise ValueError("a criterion's id is not a plain name")
    values = {"CRITERION": criterion, "BUILD": build_command}
    return re.sub(r"@(CRITERION|BUILD)@", lambda found: values[found.group(1)], (PROMPTS / "sabotage.md").read_text())


# What the reviewer is asked, and the few words each question goes by where its findings are shown.
QUESTIONS: tuple[tuple[str, str], ...] = (
    ("nothing needs it", "Is there code that nothing needs any more: left behind, never called, or kept for a case that "
                         "cannot happen?"),
    ("said twice", "Does something repeat what the project already has: a rule, a number, a helper, a piece of text?"),
    ("hidden link", "Does one part now depend on something in another part that could change without any test noticing?"),
    ("wrong place", "Is something in the wrong place, or is one file, function or type doing several jobs?"),
    ("hard to use", "Can someone who calls this code understand its interface and its error messages without reading "
                    "how it works inside?"),
)
REVIEW_FORMAT = """The file is JSON and holds nothing else:

{"findings": [{"file": "path/in/the/repository", "line": 12, "question": 2, "kind": "care", "risk": "medium", \
"what": "...", "why": "..."}]}

`file` and `line` say where to look in the checkout as it is now. `question` is the number of the question above, or for \
a fault the one it comes nearest to. `what` says in one or two plain sentences what is wrong, and `why` says in one \
sentence what it will cost. Write no links and mention nobody.

`kind` is one of these:

- "fault": the code does, or would do, the wrong thing against the specification or the ticket. A fault also has \
`"shows"`: one sentence that says when it shows, with an input, a step or a state. If you cannot say when it shows, it is \
not a fault. When the change brought the fault in, and it shows in a line the change did not touch, a fault may also have \
`"cause"`: {"file": "path/in/the/repository", "line": 34}, the line of the change that brought it in. Leave it out when the \
fault was there before the change, or when you cannot name the line.
- "care": the code works, and costs the next person work.

`risk` is what leaving it as it is would cost:

- "high": it will cause wrong behaviour, lost data or a security hole, or make the next change in that part likely to \
break something.
- "medium": it will cost the next person real work, or hide a mistake later.
- "low": worth knowing, but leaving it costs little."""
LATER = ("The ticket may leave part of the specification for a later ticket. Work it leaves out in words is not a fault, and is "
         "not to be reported, unless what is there now is wrong without it.")
EARLIER = {
    "changed": "The code it is about has been changed since.",
    "disputed": "The one who wrote the change looked at it and left it as it was.",
}
EARLIER_HEAD = ("An earlier version of this change was reviewed before you, and these findings were sent back to the one who "
                "wrote it:")
EARLIER_ASK = ("Check each of them in the code as it is now. Leave out one that has been put right, and one that you now see "
               "was mistaken. Report again one that still stands, with the same file and question. Then look for what is new.")


def _earlier(findings: Sequence[tuple[Mapping[str, object], str]]) -> str:
    """The findings sent back before, each with its end, or nothing when there are none."""
    if not findings:
        return ""
    said = "".join(f"- `{each['file']}`, line {each['line']}, question {each['question']}: {each['what']} {each['why']} "
                   f"{EARLIER[end]}\n" for each, end in findings)
    return f"{EARLIER_HEAD}\n\n{said}\n{EARLIER_ASK}\n\n"


def _review(template: str, most: int, guidelines: str | None, base: str, earlier: str = "") -> str:
    values = {"BASE": base, "EARLIER": earlier, "MOST": str(most), "FORMAT": REVIEW_FORMAT, "LATER": LATER,
              "QUESTIONS": "\n".join(f"{n}. {asked}" for n, (_, asked) in enumerate(QUESTIONS, start=1)),
              "GUIDELINES": f"- The project's own guidelines for its code are in `{guidelines}`. Hold the code to them.\n"
              if guidelines is not None else ""}
    return re.sub(r"@(BASE|MOST|FORMAT|QUESTIONS|GUIDELINES|EARLIER|LATER)@", lambda found: values[found.group(1)],
                  (PROMPTS / template).read_text())


def _base(commit: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise ValueError("the base is not a commit id")
    return commit


def review_prompt(base: str, most: int, guidelines: str | None = None,
                  earlier: Sequence[tuple[Mapping[str, object], str]] = ()) -> str:
    """What the reviewer of a change is told: fixed words, the base commit, where the project's guidelines are, and what
    an earlier review of the same ticket sent back, each with whether the worker changed or disputed it. Nothing of
    the hidden tests, or of what any other stage found, is put in."""
    return _review("review.md", most, guidelines, _base(base), _earlier(earlier))


def review_whole_prompt(base: str, most: int, guidelines: str | None = None) -> str:
    """What the reviewer of the whole project is told: the same questions of all of it, and the base commit, so that it
    can say which fault the ticket's change brought in."""
    return _review("review_whole.md", most, guidelines, _base(base))


def repair_prompt(ticket_body: str, build_command: str, crossed: Crossed | None, contract: str = "",
                  feedback: Feedback | None = None, lessons: str = "", *, unfinished: bool = False) -> str:
    """The prompt for a worker that follows an earlier attempt. crossed is None only after feedback or a limit, when
    nothing is known about the last attempt. unfinished: the branch ends in work that a limit cut short."""
    said = _said(crossed) if crossed is not None else NOTHING_BEFORE + "\n"
    if unfinished:
        said = UNFINISHED + ("\n\n" + said if crossed is not None else "\n")
    return _fill("repair.md", ticket_body, build_command, said, contract, _owner(feedback), lessons)


def from_filter(output: Mapping[str, object], before: int | None = None) -> Verdicts:
    """A filter stage's output as verdicts, with its counts when it has them (an older filter's has none). Only the
    id, the verdict and the two numbers are taken from each entry; the constructor refuses anything else."""
    listed = output.get("verdicts")
    if not isinstance(listed, list):
        raise ValueError("the filter output has no verdicts")
    items = tuple((each["id"], each["verdict"]) for each in listed)
    # A mark is taken only when it is exactly true: anything else is false, so nothing but the fixed sentence follows.
    carried = tuple(each.get("carried") is True for each in listed)
    marks = carried if any(carried) else None
    if "failing_all" not in output:
        return Verdicts(items, carried=marks)
    counts = tuple((each.get("failing"), each.get("checks")) for each in listed)
    return Verdicts(items, counts, output["failing_all"], before, marks)  # type: ignore[arg-type]


def failing_totals(signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
                   upto: int) -> list[tuple[int, object]]:
    """Each tested attempt up to and including that iteration, in order: its iteration and the checks that failed in
    all after it, or None when its filter did not count them."""
    tested = sorted(iteration for stage, iteration in signals if stage == "filter" and 0 < iteration <= upto)
    return [(iteration, outputs.get(("filter", iteration), {}).get("failing_all")) for iteration in tested]


def sent_round(signals: Mapping[tuple[str, int], str], iteration: int) -> bool:
    """Whether an attempt that met every criterion was sent round all the same: for a file's length or a finding."""
    return signals.get(("size", iteration)) == "over" or signals.get(("review", iteration)) == "send_back"


def from_run(signals: Mapping[tuple[str, int], str], outputs: Mapping[tuple[str, int], dict],
             iteration: int, *, forge: str = "github") -> Crossed | None:
    """What crosses to the worker from that iteration, or None when there is nothing. forge is the lane's kind of
    forge, for a refusal when the run recorded no CI rule."""
    size = _size_over(outputs.get(("size", iteration), {})) if signals.get(("size", iteration)) == "over" else None
    if signals.get(("review", iteration)) == "send_back" and outputs.get(("review", iteration), {}).get("sent"):
        return _sent_back(outputs[("review", iteration)], size)
    if size is not None:
        return size
    if signals.get(("pipeline", iteration)) == "failed":
        # Every criterion was met; what crosses is the pipeline's, and nothing more of the filter's.
        return from_pipeline(outputs.get(("pipeline", iteration), {}), forge)
    if ("filter", iteration) in signals:
        output = outputs.get(("filter", iteration), {})
        if output.get("verdicts") is None:
            # The filter stage writes its verdicts on every signal; a repair must not be mistaken for a first run.
            raise ValueError(f"the filter output of iteration {iteration} has no verdicts")
        earlier = failing_totals(signals, outputs, iteration - 1)
        before = earlier[-1][1] if earlier and "failing_all" in output else None
        return from_filter(output, before)  # type: ignore[arg-type]
    if signals.get(("validate", iteration)) == "build_failed":
        log = outputs.get(("validate", iteration), {}).get("build_log")
        return BuildFailed(tail(Path(log)) if log else "(the build log is missing)\n")
    if signals.get(("collect", iteration)) == "no_commit":
        # Only the fixed word is read from the output; nothing else in it reaches a worker.
        collected = outputs.get(("collect", iteration), {})
        if collected.get("refused") == "words":
            return _word_refused(collected)
        if collected.get("refused") == "protected":
            return ProtectedRefused(_plain_path(collected.get("path")))
        if collected.get("refused") != "workflows":
            if signals.get(("implement", iteration)) == "timeout" and sent_round(signals, iteration - 1):
                # The worker ran out of time over what was sent back: the next is told it again, as it was put.
                return from_run(signals, outputs, iteration - 1, forge=forge)
            return NoCommit()
        # The kind of forge from the run's CI rule, as prepare recorded it, or the lane's when it recorded none
        # (collect then asked the lane's forge); GitHub's words unless it is gitlab.
        rule = outputs.get(("prepare", 0), {}).get("ci_rule")
        kind = rule.get("forge") if isinstance(rule, dict) else forge
        return Refused("gitlab") if kind == "gitlab" else Refused()
    return None
