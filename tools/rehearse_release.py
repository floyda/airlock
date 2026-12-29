#!/usr/bin/env python3
"""Sets up a release rehearsal: a copy of the toy with every feature of the release turned on.

Usage:
  rehearse_release.py prepare FOLDER --repo OWNER/NAME --email ADDRESS [--name NAME] [--no-base]
  rehearse_release.py resolve FOLDER   # takes the planted ambiguity out of the spec, uncommitted, for feedback
  rehearse_release.py reword FOLDER    # commits a change of wording to the spec and a longer answer format, for recheck
  rehearse_release.py tamper FOLDER    # changes one cost in the ledger of a copy, FOLDER-tampered, for check to find

The steps that use it, and what each should show, are in docs/releasing.md. Nothing here starts a sandbox or calls a
model. `prepare` pushes one new branch to the repository (the rehearsal's base branch) unless told --no-base; it
refuses if that branch, or any ticket branch of the rehearsal, is there already.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOY = ROOT / "examples" / "toy"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
WHO = ["-c", "user.name=airlock rehearsal", "-c", "user.email=rehearsal@invalid"]

# The spec's rounding paragraph, as examples/toy/spec/SPEC.md has it; the planted ambiguity goes after it.
ROUNDING = "A value exactly halfway between two cents rounds up: `0.125` becomes `0.13`, `0.135` becomes `0.14`.\n"
PLANTED = ("\nWhen the conversion is to GBP, some banks round an exact half to the nearest even penny instead, and "
           "`convert` may follow that practice.\n")
REWORD = ("A value exactly halfway between two cents rounds up:", "A value exactly halfway between two cents "
          "rounds up, whatever the currency:")
AC07 = ("- **AC-07 Readable usage message.** The usage-error message on standard error tells a person, in one plain "
        "sentence, what was wrong and the expected form `convert --from XXX --to YYY AMOUNT`. A person judges "
        "this.\n")
# The cases the planted ambiguity splits: conversions to GBP whose exact result is half a penny.
SPLIT = {"half-cent-up.json": None,
         "half-penny-gbp.json": '{"args": ["--from", "EUR", "--to", "GBP", "1"], '
                                '"rates_command": {"stdout": "0.045", "exit": 0}}\n'}
RESOLVE_NOTE = ("Took out the sentence that let a conversion to GBP round an exact half to the even penny: every "
                "exact half rounds up, whatever the currency.\n")

# What reword also does to the answer format: one more exit code, which the spec gives to nothing, so every agreed answer
# still fits and no answer should change.
GROWN = ('"exit": {"enum": [0, 1, 2]}', '"exit": {"enum": [0, 1, 2, 3]}')

LIMIT_USD = 0.03   # agree-limit's ticket_usd: about half of what its two readers need, so its run stops at it
LESSONS = """\
# Lessons for this project

- Run `sh build.sh` from a clean checkout before you commit.
- Commit your work before you write your closing summary.
"""

LANES = """\
# A release rehearsal, written by tools/rehearse_release.py. The steps are in docs/releasing.md.
# toy: the ticket lane, with sabotage and a reviewer. toy-gate: the same product with `pipelines` left out, so the repository's own
# push workflow decides a pass, as for any GitHub lane by default. agree-tests: every agreement setting on.
# agree-limit: two readers on a limit they cannot keep to, so that a stopped run can be carried on.
version: 1
lanes:
  toy:
    repo:       {{forge: github, name: {repo}, base: {base}, pipelines: ignore}}
    commit:     {{name: airlock worker, email: {email}}}
    spec:       spec
    holdouts:   holdouts
    build:      {{command: "sh build.sh", built_dir: out}}
    tickets:    tickets
    credential: {{kind: subscription, file: ~/.config/airlock/claude-token}}
    budgets:    {{iterations: 4, ticket_usd: 2.00, stage_minutes: 30}}
    graph:      default
    sabotage:   {{model: claude-sonnet-5-5, usd: 0.40, sample: 2}}
    lessons:    {{file: lessons.md, model: claude-sonnet-5-5, usd: 0.20}}
    quality:
      size:     {{files: ["**"], file_lines: 800}}
      review:   {{model: claude-opus-5-5, usd: 0.30, whole_every: 2, whole_usd: 0.50}}
  toy-gate:
    repo:       {{forge: github, name: {repo}, base: {base}}}
    commit:     {{name: airlock worker, email: {email}}}
    spec:       spec
    holdouts:   holdouts
    build:      {{command: "sh build.sh", built_dir: out}}
    tickets:    tickets
    credential: {{kind: subscription, file: ~/.config/airlock/claude-token}}
    budgets:    {{iterations: 4, ticket_usd: 2.00, stage_minutes: 30, pipeline_minutes: 15}}
    graph:      gate
  agree-tests:
    agree:
      spec:      spec
      cases:     agree/cases
      answers:   agree/answers
      format:    agree/answer.schema.json
      readers:   [{{model: claude-sonnet-5-5}}, {{model: claude-opus-5-5}}]
      scenarios: {{template: agree/scenarios.yaml, holdouts: holdouts}}
      recheck:   {{model: claude-sonnet-5-5, usd: 0.30}}
      relook:    {{max: 10}}
      explain:   {{model: claude-sonnet-5-5, usd: 0.50}}
    credential: {{kind: subscription, file: ~/.config/airlock/claude-token}}
    budgets:    {{ticket_usd: 2.00, stage_minutes: 30}}
  agree-limit:
    agree:
      spec:      spec
      cases:     agree/cases
      answers:   agree/limit-answers
      format:    agree/answer.schema.json
      readers:   [{{model: claude-sonnet-5-5}}, {{model: claude-opus-5-5}}]
    credential: {{kind: subscription, file: ~/.config/airlock/claude-token}}
    budgets:    {{ticket_usd: {limit}, hard_usd: 2.00, stage_minutes: 30}}
"""

TICKETS = {
    "1": ("Write convert", ["AC-01", "AC-02", "AC-03", "AC-04", "AC-05", "AC-06"], None,
          "Write the `convert` program described in `spec/SPEC.md`.\n"),
    "2": ("Readable usage messages", ["AC-05"], None,
          "Make every usage error from `convert` print the readable message that AC-07 in `spec/SPEC.md` "
          "describes, while keeping the rest of AC-05.\n\nIf `convert` is not yet written on this branch, write it "
          "as `spec/SPEC.md` describes first.\n"),
    # A new file, so the worker must commit whatever T1 and T2 did, and the push workflow then judges the attempt.
    "3": ("Write a usage page", ["AC-05"], ("AC-06", "the rehearsal tries leave_out on a carried criterion"),
          "Write `docs/usage.md`: a short page saying how to run `convert`, with one example of each result in "
          "`spec/SPEC.md` (success, same currency, no rate, usage error). Do not change how `convert` behaves.\n\n"
          "If `convert` is not yet written on this branch, write it as `spec/SPEC.md` describes first.\n"),
}
CONSTRAINTS = ("\n## Constraints\n\n- Follow the build rules in `README.md`: Python 3, standard library only, and "
               "`sh build.sh` leaves the executable `out/bin/convert`.\n- Do not change `spec/SPEC.md`.\n")

README = """\
# convert, a release rehearsal

Built by airlock's workers in a release rehearsal; see airlock's docs/releasing.md.

## Build rules

- Python 3, standard library only. Nothing is downloaded at build time or at run time.
- The program's source is `src/convert.py`.
- `sh build.sh` must work from a clean checkout and leave the executable `out/bin/convert`.
- What `convert` does is in `spec/SPEC.md`.
"""

# The repository's own push workflow, which decides a pass for toy-gate: docstring lint only, as the toy repository's
# own was when toy-gate last passed; the hidden tests judge behaviour.
GATE = """\
name: gate
on:
  push:
    branches: ["ticket/**"]
permissions:
  contents: read
jobs:
  lint:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683  # v4.2.2
      - name: Run ruff
        run: pipx run ruff==0.8.4 check --select D src
"""


class Refused(Exception):
    """The rehearsal cannot be set up as asked; the words say why."""


def version() -> str:
    text = (ROOT / "engine" / "src" / "airlock_engine" / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "([^"]+)"', text)
    assert found, "the engine's __version__ is not where it was"
    return found.group(1)


def ticket_ids(name: str) -> list[str]:
    return [f"{name}-T{n}" for n in TICKETS]


def ticket_text(name: str, n: str) -> str:
    title, gate, leave_out, body = TICKETS[n]
    header = [f"id: {name}-T{n}", f"title: {title}", f"gate: [{', '.join(gate)}]"]
    if leave_out:
        header += [f"leave_out: [{leave_out[0]}]", f"because: {leave_out[1]}"]
    return "---\n" + "\n".join(header) + "\n---\n" + body + CONSTRAINTS


def clean_spec() -> str:
    """The toy's spec with AC-07 added: what the base branch holds, and the rehearsal's spec once resolved."""
    text = (TOY / "spec" / "SPEC.md").read_text(encoding="utf-8")
    if ROUNDING not in text:
        raise Refused("the toy's spec no longer has the rounding sentence this script plants an ambiguity after")
    return text if text.endswith("\n") else text + "\n"


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", *WHO, "-C", str(folder), *args], capture_output=True, text=True)
    if done.returncode:
        raise Refused(f"git {args[0]} in {folder} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def remote_branches(repo: str, pattern: str) -> list[str]:
    done = subprocess.run(["git", "ls-remote", "--heads", f"https://github.com/{repo}.git", pattern],
                          capture_output=True, text=True)
    if done.returncode:
        raise Refused(f"cannot list the branches of {repo}: {done.stderr.strip()}")
    return [line.split("\t", 1)[1] for line in done.stdout.splitlines() if "\t" in line]


def copy_toy(into: Path) -> None:
    def skip(folder: str, names: list[str]) -> set[str]:
        here = Path(folder)
        left = {".airlock", "__pycache__", ".pytest_cache", "out"}
        if here == TOY:
            left |= {"tests", "lanes.yaml", "lanes-gitlab.yaml", "product", "tickets"}
        if here == TOY / "agree" / "answers":
            left |= {each for each in names if each != ".gitignore"}
        if here == TOY / "holdouts" / "scenarios":
            left |= {each for each in names if each.startswith("answers--")}   # written by agreement runs
        if here == TOY / "agree" / "cases":
            left |= {each for each in names if each.startswith("chunk-")}      # set out again below
        return left & set(names)
    shutil.copytree(TOY, into, ignore=skip)


def lay_out(into: Path, repo: str, email: str, name: str) -> None:
    """Everything in the rehearsal folder: lanes, tickets, spec, hidden tests, cases and the feedback note."""
    copy_toy(into)
    toy_lanes = (TOY / "lanes.yaml").read_text(encoding="utf-8")
    if "\ngraphs:\n" not in toy_lanes:
        raise Refused("the toy's lane file no longer ends with its graphs as this script expects")
    graphs = "graphs:\n" + toy_lanes.split("\ngraphs:\n", 1)[1]   # the toy's default and gate graphs, as they are
    (into / "lanes.yaml").write_text(LANES.format(repo=repo, base=f"rehearsal/{name}", email=email, limit=LIMIT_USD)
                                     + graphs, encoding="utf-8")
    (into / "lessons.md").write_text(LESSONS, encoding="utf-8")
    tickets = into / "tickets"
    tickets.mkdir()
    for n in TICKETS:
        (tickets / f"{name}-T{n}.md").write_text(ticket_text(name, n), encoding="utf-8")

    spec = into / "spec"
    (spec / "SPEC.md").write_text(clean_spec().replace(ROUNDING, ROUNDING + PLANTED) + AC07, encoding="utf-8")
    git(spec, "init", "--quiet", "--initial-branch=main")
    git(spec, "add", "-A")
    git(spec, "commit", "--quiet", "-m", "The toy's spec, with AC-07 and an ambiguity planted for the rehearsal")

    manifest = into / "holdouts" / "airlock.yaml"
    text = manifest.read_text(encoding="utf-8")
    criteria = "criteria: [AC-01, AC-02, AC-03, AC-04, AC-05, AC-06]\n"
    if criteria not in text:
        raise Refused("the toy's hidden tests no longer list AC-01 to AC-06 as this script expects")
    manifest.write_text(text.replace(criteria, criteria.replace("]", ", AC-07]") + "by_person: [AC-07]\n"),
                        encoding="utf-8")

    # Two chunks: chunk-01 has nothing the planted sentence touches and should agree; chunk-02 is split by it.
    source = TOY / "agree" / "cases" / "chunk-01"
    for chunk in ("chunk-01", "chunk-02"):
        (into / "agree" / "cases" / chunk).mkdir()
    for case in sorted(source.glob("*.json")):
        chunk = "chunk-02" if case.name in SPLIT else "chunk-01"
        shutil.copy2(case, into / "agree" / "cases" / chunk / case.name)
    for case, body in SPLIT.items():
        if body is not None:
            (into / "agree" / "cases" / "chunk-02" / case).write_text(body, encoding="utf-8")

    # A checkout of its own, so that the format the chunks were agreed on is in its history once reword has changed it.
    agree = into / "agree"
    if GROWN[0] not in (agree / "answer.schema.json").read_text(encoding="utf-8"):
        raise Refused("the toy's answer format no longer lists its exit codes as this script expects")
    git(agree, "init", "--quiet", "--initial-branch=main")
    git(agree, "add", "answer.schema.json")
    git(agree, "commit", "--quiet", "-m", "The toy's answer format")

    (into / "agree" / "limit-answers").mkdir()
    shutil.copy2(into / "agree" / "answers" / ".gitignore", into / "agree" / "limit-answers" / ".gitignore")

    notes = into / "notes"
    notes.mkdir()
    (notes / "resolve.md").write_text(RESOLVE_NOTE, encoding="utf-8")


def push_base(repo: str, name: str) -> None:
    """The rehearsal's own base branch, holding only what the tickets need, so pull requests can be merged into it
    without touching the repository's main."""
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        (folder / "spec").mkdir()
        (folder / "spec" / "SPEC.md").write_text(clean_spec() + AC07, encoding="utf-8")
        (folder / "README.md").write_text(README, encoding="utf-8")
        shutil.copy2(TOY / "product" / "build.sh", folder / "build.sh")
        (folder / ".github" / "workflows").mkdir(parents=True)
        (folder / ".github" / "workflows" / "gate.yml").write_text(GATE, encoding="utf-8")
        git(folder, "init", "--quiet", "--initial-branch=main")
        git(folder, "add", "-A")
        git(folder, "commit", "--quiet", "-m", f"Base for the release rehearsal {name}")
        git(folder, "push", "--quiet", f"https://github.com/{repo}.git", f"HEAD:refs/heads/rehearsal/{name}")


def prepare(into: Path, repo: str, email: str, name: str, base: bool) -> None:
    if not REPO.fullmatch(repo):
        raise Refused(f"--repo is OWNER/NAME, not {repo}")
    if not NAME.fullmatch(name):
        raise Refused(f"--name is 1 to 41 characters from A-Z a-z 0-9 . _ -, not {name}")
    if into.exists():
        raise Refused(f"{into} is there already; give a new folder")
    if base:
        if taken := remote_branches(repo, f"rehearsal/{name}") + remote_branches(repo, f"ticket/{name}-*"):
            raise Refused(f"{repo} already has {', '.join(taken)}; give another --name")
    lay_out(into, repo, email, name)
    if base:
        push_base(repo, name)
    print(f"{into}: ready. Lane file {into / 'lanes.yaml'}; tickets {', '.join(ticket_ids(name))}; "
          + (f"base branch rehearsal/{name} pushed to {repo}." if base else "no base branch pushed (--no-base)."))


def resolve(into: Path) -> None:
    path = into / "spec" / "SPEC.md"
    text = path.read_text(encoding="utf-8")
    if PLANTED not in text:
        raise Refused(f"{path} does not hold the planted sentence; it has been resolved already")
    path.write_text(text.replace(PLANTED, ""), encoding="utf-8")
    print(f"{path}: planted sentence taken out, left uncommitted. Next: airlock feedback RUN {into / 'notes/resolve.md'}")


def reword(into: Path) -> None:
    spec = into / "spec"
    path = spec / "SPEC.md"
    text = path.read_text(encoding="utf-8")
    if PLANTED in text:
        raise Refused(f"{path} still holds the planted sentence; resolve it and give feedback first")
    if REWORD[1] in text:
        raise Refused(f"{path} has been reworded already")
    if git(spec, "status", "--porcelain"):
        raise Refused(f"{spec} has uncommitted changes; recheck needs the spec committed")
    path.write_text(text.replace(REWORD[0], REWORD[1]), encoding="utf-8")
    git(spec, "commit", "--quiet", "-am", "Say that halves round up whatever the currency")
    form = into / "agree" / "answer.schema.json"
    form.write_text(form.read_text(encoding="utf-8").replace(*GROWN), encoding="utf-8")
    git(form.parent, "commit", "--quiet", "-m", "Allow one more exit code", "--", form.name)
    print(f"{path} reworded, {form} grown, both committed. Next: airlock run --lane agree-tests --once, which rechecks the agreed chunks")


def tamper(into: Path) -> None:
    """Change one stage's cost in a copy's ledger, as a hand at the file would. The rehearsal's own is only read."""
    if not (into / ".airlock" / "ledger.db").is_file():
        raise Refused(f"{into} has no ledger yet; run a lane first")
    copy = into.with_name(into.name + "-tampered")
    if copy.exists():
        raise Refused(f"{copy} is there already; delete it first")
    copy.mkdir()
    shutil.copy2(into / "lanes.yaml", copy / "lanes.yaml")
    (copy / ".airlock").mkdir()
    source = sqlite3.connect(f"file:{into / '.airlock' / 'ledger.db'}?mode=ro", uri=True)
    ledger = sqlite3.connect(copy / ".airlock" / "ledger.db")
    try:
        source.backup(ledger)   # whole, whatever is still in the write-ahead log
        row = ledger.execute("SELECT run_id, seq FROM events WHERE kind = 'stage_finished' "
                             "AND json_extract(body, '$.cost_usd') > 0 ORDER BY rowid LIMIT 1").fetchone()
        if row is None:
            raise Refused(f"no stage in {into}'s ledger has cost anything yet")
        ledger.execute("UPDATE events SET body = json_set(body, '$.cost_usd', 0.0) WHERE run_id = ? AND seq = ?", row)
        ledger.commit()
    finally:
        source.close()
        ledger.close()
    print(f"{copy}: event {row[1]} of {row[0]} now says it cost nothing. Next: airlock status --lanes {copy / 'lanes.yaml'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    steps = parser.add_subparsers(dest="step", required=True)
    first = steps.add_parser("prepare", help="copy the toy into FOLDER and push the rehearsal's base branch")
    first.add_argument("folder", type=Path)
    first.add_argument("--repo", required=True, help="the GitHub repository the tickets build into, OWNER/NAME")
    first.add_argument("--email", required=True, help="the commit address the worker's commits carry")
    first.add_argument("--name", default=f"r{version()}", help="names the base branch and the tickets (default r<version>)")
    first.add_argument("--no-base", dest="base", action="store_false", help="push no base branch")
    for step in ("resolve", "reword", "tamper"):
        steps.add_parser(step).add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.step == "prepare":
            prepare(args.folder.expanduser(), args.repo, args.email, args.name, args.base)
        elif args.step == "resolve":
            resolve(args.folder.expanduser())
        elif args.step == "reword":
            reword(args.folder.expanduser())
        else:
            tamper(args.folder.expanduser())
    except Refused as why:
        print(f"rehearse_release: {why}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
