# Rehearsing a release

Before a release is tagged, every feature it adds is tried for real once, on the toy, on the owner's Mac. This page is that rehearsal, step by step. It takes a little over an hour. The 0.7.0 rehearsal cost $1.20 at API prices. It is run from the version-bump pull request's branch, before that pull request merges, so a defect it finds is fixed before the tag.

Most of it runs unattended. Three steps need a person: merging two pull requests into the rehearsal's own base branch, and keeping one verdict on a criterion a person judges.

`tools/rehearse_release.py` sets it up. It makes no model call and starts no sandbox. It copies the toy into a folder of its own, with every feature switched on, and pushes one new base branch for the tickets to build into, so nothing is merged into the repository's `main`.

## What is needed

Everything on [Getting started](getting-started.md), and:

- a GitHub repository for the toy to build into, with Actions on (the `toy-gate` lane is judged by its push workflow);
- a fresh name for the rehearsal, if this version has been rehearsed before. The default is `r` and the version, such as `r0.5.0`; the script refuses a name whose base branch or ticket branches are already on the repository;
- Playwright's Chromium, or `AIRLOCK_CHROMIUM` naming a Chromium, for the browser tests. One Playwright has already downloaded will do, such as the one under `~/Library/Caches/ms-playwright`.

## Before the rehearsal

From a worktree of the release branch, with no run going:

| Step | Command | What it should show |
|---|---|---|
| 1 | `uv sync`, then the quick checks in `CLAUDE.md` | All pass; `check_generic` and `check_docs` clean |
| 2 | `uv run airlock-sandbox build-image` | Builds `airlock-base:dev` and `airlock-reader:...` |
| 3 | `uv run airlock-sandbox check-image airlock-base:dev`, and the same for the reader image's name | "holds this checkout's harness", for both |
| 4 | `uv run pytest -m "sandbox or docker" -q -rfEs` | All pass. To rerun one test by its id, keep the `-m`: without it the default options leave the test out |
| 5 | `uv run pytest -m browser -q` | All pass, none skipped |

The base image now holds the new harness, so every other project on this Mac needs `airlock images` for its lanes before its next run.

## Set it up

```
uv run python tools/rehearse_release.py prepare FOLDER --repo OWNER/NAME --email ADDRESS
```

`FOLDER` is a new folder in your workspace, beside your other projects, such as `~/Workspace/rehearsal-0.7.0`; never one directly in your home directory. The page writes `FOLDER` for it from here on. `ADDRESS` is the commit address the worker's commits carry, such as your GitHub no-reply address. The folder then holds:

- `lanes.yaml`: `toy` (with `sabotage`, `lessons`, and `quality` with a length limit and a reviewer that reads the whole project after every second ticket), `toy-gate` (which leaves `pipelines` out, so the repository's push workflow decides a pass, as for any GitHub lane by default), `agree-tests` (with `scenarios`, `recheck`, `relook` and `explain`), and `agree-limit`, two readers held to $0.03, about half of what they need, with a `hard_usd` of $2.00;
- `lessons.md`: two lines of the owner's advice for the workers of `toy`;
- the spec as a git checkout of its own, so `recheck` has a commit to compare with, and the answer format in another, so an older format can be found. It has an extra criterion, AC-07, that a person judges, and one planted sentence that lets a conversion to GBP round an exact half either way;
- the toy's cases in two chunks: `chunk-01`, which the planted sentence does not touch, and `chunk-02`, two conversions to GBP whose exact result is half a penny;
- three tickets, `NAME-T1` to `NAME-T3`: the toy ticket; one that adds to AC-05 and is judged on what T1 delivered too; and one for `toy-gate`, a usage page, that leaves a carried criterion out.

The base branch, `rehearsal/NAME`, holds only the build rules, `build.sh`, the spec and a lint workflow.

## The rehearsal

Every command is run from the release worktree with `uv run airlock ... --lanes FOLDER/lanes.yaml`; the table leaves that out. Keep `airlock serve --port 8481` running in another terminal to watch.

| Step | Command | What it should show |
|---|---|---|
| 1 | `check` | Refused: no stubs run has passed on the hidden tests |
| 2 | `stubs --lane toy` | `stubs-1: passed`. One pass counts for `toy-gate` too: same hidden tests |
| 3 | `check` | Nothing wrong; notes are fine. No note that the spec is outside a git checkout |
| 4 | `run --lane agree-tests --once` | One pool run. Both readers start together, two sandboxes and no more, and read both chunks in one session. `chunk-01` agrees, its scenarios are written, and the stubs are tried once, at the end. `chunk-02` splits, is looked at again (relook), and is handed back after the explainer has run. A pool that hands a chunk back judges no base branch |
| 5 | `report pool-1` | The cases that split, the explainer's account of why, and one line for the reader sessions: `2`, the first reading and the second look (relook), each with its cases and cost |
| 6 | `python tools/rehearse_release.py resolve FOLDER`, then `feedback pool-1 FOLDER/notes/resolve.md` | Accepted. `spec/CLARIFICATIONS.md` gains the note, the spec checkout gains a commit, round 2 agrees `chunk-02`, writes its scenarios and judges. The output says to agree `chunk-01` again |
| 7 | `check` | Refused: the hidden tests hold scenarios written from 2 specs |
| 8 | `run --lane agree-tests --once` | `chunk-01-1: passed`. The first recheck: "listed and read again" and "the checker left out read as well" in its report |
| 9 | `check` | Nothing wrong. If it asks for stubs, `stubs --lane toy` |
| 10 | `run --lane toy`, in a terminal of its own | It follows the lane. `NAME-T1-1: passed`, a pull request opened, then "waiting for" that pull request. Leave it running |
| 11 | `report NAME-T1-1` | The sabotage stage's line, "Review of the change", and "The workers were given the owner's lessons". The pull request has "Review notes" |
| 12 | Person: merge that pull request into `rehearsal/NAME` | Within a minute or so the command in step 10 starts `NAME-T2` with nothing typed. It passes and waits again |
| 13 | `stop --lane toy` | The command in step 10 ends, and says it was asked to stop. Without this it would start `NAME-T3`, which is for `toy-gate` |
| 14 | `report NAME-T2-1` | "Judged on 6 criteria: 1 its own, 5 carried from NAME-T1", and AC-07 listed for a person to judge. "Review of the whole project" too, since this is the second ticket |
| 15 | Person: merge that pull request too. Then `judge --lane toy`, and `judged --lane toy AC-07 met "rehearsal verdict"` with `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0="airlock rehearsal"` before it so the verdict is not in your name | Every criterion met on the base branch, and a verdict kept; the dashboard's run list shows it under people |
| 16 | `run --lane toy-gate NAME-T3` | Waits for the push workflow on each attempt that meets every criterion; passes once the workflow is green. `report` says "Judged on 5 criteria: 1 its own, 4 carried" and names AC-06 as left out, with its reason. A worker that commits nothing in two iterations running ends the run (`stuck`, then `attempts_exhausted`): T3 asks for a new file so that it cannot |
| 17 | `python tools/rehearse_release.py reword FOLDER`, then `check`, then `run --lane agree-tests --once` | `reword` also gives the answer format one more exit code. `check` refuses, since the chunks are to be agreed again, and its note says how large the change to the specification is; it names no chunk to be read whole. Then a pool run of both chunks, whose report says "answer format changed: all N agreed answers fit it" for each. Its checkers work two at a time, and the cases to read go to one pair of readers. For each, the checker lists the cases the change could alter, they are read again with a sample of the rest ("listed and read again", "the checker left out read as well"), and the rest are carried. Then the stubs are tried once, and the base branch of both ticket lanes is judged: every delivered criterion met |
| 18 | `run --lane agree-limit chunk-01` | Both readers are stopped: `failed`, `over_budget`. The live view says the run was near its limit, how many cases were left, and the command that allows more. `status` says to resume it |
| 19 | `resume chunk-01-N`, with that run's id | Refused: says what the run has spent, and that `--usd` is needed |
| 20 | `resume chunk-01-N --usd X`, with X three cents above what it has spent, and within about five seconds, in another terminal, `allow chunk-01-N --usd 2` | `allow` prints the old limit and the new one. If it says the run is not going, it came before the run had started again: send it once more. The run passes, and `report` shows it spent more than X (the two readers need about six cents more). If it kept within X, the raised limit was accepted and not tried: say so in the results. A reader that had finished before the stop is not started again |
| 21 | `allow chunk-01-N --usd 2` again | Refused: the run is not going |
| 22 | `report NAME-T1-1`, then `check --head HASH` with the hash at the end of its last line | "chain intact", and the hash's place in the chain |
| 23 | `python tools/rehearse_release.py tamper FOLDER`, then `airlock status --lanes FOLDER-tampered/lanes.yaml` | "chain BROKEN", naming the event that was changed. Only the copy is changed |
| 24 | `features`, then `check` with `reviewed: 0.6.0` added at the top of the lane file, and again with `reviewed: 0.7.0` | `features` lists each lane's optional settings as on, off or default, with the release each came in: `lessons` is on for `toy` and off for `toy-gate`. The first `check` adds a note that airlock has settings newer than 0.6.0; the second does not. A note never stops a run |
| 25 | `list` | Under `agree-tests`, the commit of the specification each chunk was last agreed on: after step 17, one commit for both |
| 26 | `spend` | Each lane's cost; the whole rehearsal under $2 |

On the dashboard, check by eye:

- the run list folds each ticket's and chunk's runs into one row, and its key says what each name means;
- a ticket run's page shows the sabotage and review boxes, the reviewer's findings behind their button, no stop box on a pass, and carried criteria marked "from earlier work";
- the first pool run's page opens on its last round; step back to "explain: done" to see the hand-back, the second look and why the readers disagreed. The second pool run's page shows the recheck for each chunk;
- after a hard reload the page is the new code.

If step 4's `chunk-02` agrees in round 1, the readers happened to read the planted sentence the same way, and the hand-back, explain and feedback were not tried. Set up a fresh folder with another `--name` and run the steps again.

## Write down the results

Keep one line per step: what it showed, the run id and its cost. A step that showed something else is a defect: fix it on the release branch, then rerun that step and those after it that it touches, in a fresh rehearsal folder if the ledger is in the way (`prepare` with another `--name`).

## Clean up

- Close any pull requests the rehearsal left open. Leave its branches: the next rehearsal takes a new name.
- Stop the dashboard, and delete `FOLDER-tampered`.
- Then follow "Cutting a release" in `CLAUDE.md`: merge the version-bump pull request, tag, and make the GitHub release.
- On each machine that then takes the release, follow [After updating airlock](operating.md#after-updating-airlock). One of its steps is `airlock features` on each lane file there: choose what to turn on, and move `reviewed` on.

## Not covered yet

`carry: false`, `retired`, `quality.guidelines`, a file that breaks the size limit, a test that is run again alone after it did not pass beside others, `carried_suspect`, a GitLab lane, a dropped connection, the meter suite, lessons drafted from what keeps happening (it takes the same trouble on two tickets), a run that waits out a usage limit, an agreement run too large for one session, a case over 64 KB, and what the `review-spec` skill finds are not in the rehearsal.
