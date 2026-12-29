# Changelog

What each release of airlock changed, newest first. Each release adds its section here in the pull request that bumps the version; the GitHub release carries the same words.

## 0.7.0 (28 December 2026)

airlock 0.7.0 spends less time and money on a product that keeps growing. Hidden tests run side by side. An answer format that has only gained something keeps the answers already agreed, so a product no longer needs a lane for each new feature. A new optional quality stage looks at what hidden tests cannot see: whether the next person can read the code and change it.

**Before the first run on 0.7.0**, with no run going, read "After updating airlock" in `docs/operating.md`. The base image must be built again. If a twin or a checker shares a fixed port or a file between scenarios, or the program under test uses UDP, set `at_once: 1` in the hidden tests' `airlock.yaml`.

### Faster hidden tests

- **Hidden tests run side by side.** One runs for each processor of the test sandbox, four at most, in the stubs check, a ticket's tests and `airlock judge`. One that does not pass is run again alone, and only that result counts. On a real project's 1,935 tests the results were the same, 1.7 times faster on two processors and over three times on four. OpenShell gives each sandbox two; `docs/openshell-notes.md` says how to change that (#78).
- **The stubs are tried once a draft.** After a spec edit they wait for the run that agrees the last chunk from the older spec, on any agreement lane. A weak scenario that an earlier run wrote is written again by its lane, with nothing read (#78).

### Agreement runs on a growing product

- **An answer format that has only grown keeps its agreed answers.** When every agreed answer of a chunk still fits the new format, checked with no model, the chunk goes to its checker like any other and its untouched cases are carried. It used to be read whole. **Commit a format before agreeing a chunk on it**, or its next change reads that chunk whole (#79).
- **A checker is shown every line of a change.** It is handed the change to the specification in small parts, and a short list of what changed in the format. airlock checks that it saw them all. If not, a fresh checker tries once, and then the chunk is read whole. A checker costs more for it, about $0.25 on a large specification: raise `recheck.usd` if chunks are read whole as `over_budget` (#79).
- **`airlock check` says what the next run will read.** It gives the size of the change to the specification, warns near the limit, and names the chunks that will be read whole and why. The limit is now 128 KB; it was 64 KB (#79).

### Code that can be changed

- **`quality` on a ticket lane**, off until set. Each part can be left out (#80):
  - `guidelines`: every worker is told to follow the project's own guidelines file, and may not change it.
  - `size`: a worker that made a file longer than the limit is sent round once to split it. This never fails a ticket.
  - `review`: a model reads each change before delivery, and the whole project after every fifth ticket. Its findings go in the pull request, `airlock report` and the dashboard, and never stop a ticket.

### Fixes

- **A test that failed on a busy machine.** The test of readers stopped at a metered limit did not allow for a call counted twice, which the count is meant to do. The count itself has not changed.
- **A run could be given a number the ledger already held**, and then stopped before it began. It happened after an agreement run had been numbered past an answers folder from another ledger. Nothing was spent or lost.

## 0.6.0 (23 December 2026)

airlock 0.6.0 makes agreement runs faster and cheaper, and keeps their work when a limit stops them. Both readers work at once, and after a specification edit the cases to read are shared among as few readers as hold them. `airlock run` now follows its lane from one ticket to the next. Workers can be given the owner's lessons, and the ledger shows when something else has changed it. `airlock features` lists the settings a lane does not use, and a new skill gives quick feedback on a specification.

**Before the first run on 0.6.0**, with no run going, read "After updating airlock" in `docs/operating.md`. The base image must be built again. On a machine with the meter, run `airlock meter install` again. Add `--once` to any script that expects one run. Do not go back to an older airlock on the same ledger.

### Faster and cheaper agreement runs

- **The readers of an agreement run work side by side**, two at most, so a round takes about as long as its slower reader. Both are held to the run's one cost limit, and each one's cost is recorded as its own. What a reader is given has not changed. **On a `cap: meter` lane, run `airlock meter install` again** when no run is going: an older meter cannot tell two readers' spend apart, and an agreement lane starts nothing on it.
- **Fuller reader sessions.** After a spec edit, `airlock run --lane NAME` checks every stale chunk first, two at a time. It then shares the cases to read, whichever chunk they are from, among as few pairs of readers as hold them: at most 300 cases, and `chunk_kb`, each. A reader costs about the same for 20 cases as for 300, so an edit that touches a few cases of many chunks costs far less. **One run now pays for every checker and the readers: raise `ticket_usd` on a lane with many chunks.** A chunk of more than 300 cases is read over several sessions. `airlock report` says how many cases each session held and what it cost.
- **The stubs are tried once for each `airlock run`** of an agreement lane, after its last pool, and the base branches are judged once after that. Both used to follow every pool. A weak test now puts back every scenario the run wrote. The agreed answers stay, and the next `airlock run --lane NAME` writes the scenarios from them again, with nothing read or paid for.

### Limits that lose no work

- **An agreement run that reaches its limit loses no finished work.** At 80% of `ticket_usd` it tells you what it has spent and what is left (a new notification kind, `limit_near`). `airlock allow RUN --usd N` lets that run spend more, up to the lane's `hard_usd`. A run that stopped is carried on with `airlock resume RUN`, with `--usd N` when it reached its limit: only a reader that was cut off reads again. It is refused when the specification, cases, answer format or models have changed. A run an older airlock made is not resumed.
- **On a `cap: meter` lane, `ticket_usd` is held by the meter's figure**, plus the engine's count for the call still open. The engine's own count is high on purpose, so runs used to stop well before they had spent their limit. **They now spend closer to it.**

### A lane that runs itself

- **`airlock run` follows its lane.** With no ticket named, it no longer ends after one run. It waits, with no model, for the pull request to be merged or closed and starts the next ticket, or reads the chunks not yet agreed, and it waits out the usage limit and the meter's daily limit. It ends when something needs a person. **A script that expects one run must add `--once`.** `budgets.follow_hours` (24) is the longest it waits for one pull request, `airlock stop --lane NAME [--now]` ends it, the dashboard shows it, and there are two new notifications, `follow_waiting` and `follow_ended`: a lane file that leaves `notify.events` out gets both (#67).
- **`airlock features` says which settings a lane does not use.** For each lane it prints every optional setting: on, off or default, the release it came in, and one line on what it does. No model, and it starts nothing. A lane file may say `reviewed: 0.5.0` at the top: `airlock check` then adds a note, which never stops a run, when airlock has settings newer than that. After updating airlock, run it on each lane file, choose, and move `reviewed` on (#74).
- **Lessons for a lane's workers.** `lessons: {file, model, usd}` on a ticket lane gives every ticket worker the owner's short advice on how to work on the project, at most 4 KB, after the ticket. A file that names a criterion or a scenario, or quotes a hidden test, is refused by `check` and stops a run before its worker starts. When the same thing has happened on two or more tickets, a model drafts lessons after the run into `.airlock/lessons-suggested.md`; only the owner adopts one, alone or with the new `add-lesson` skill. `report`, `list` and the dashboard say which lessons a run had and how many suggestions wait (#66).

### Reviewing a specification

- **A skill that gives quick feedback on a specification.** `review-spec`, installed with `airlock skills install`, reads the whole specification in your own Claude Code and reports what is missing, contradicting, left behind by an edit, repeated or not needed, with the words quoted. It changes nothing without your yes, and never opens the cases, the answers or the hidden tests. In two real tries it found 3 of 6 missing rules each time, so it never stands in for the readers. `airlock list` now says which commit of the specification each chunk was last agreed on, which is what the skill compares an edit with (#75).

### The ledger

- **The ledger is tamper-evident.** Each run and event is linked to the one before by a hash. `check`, `report`, `status`, `export` and the dashboard name the first row that something other than airlock changed, removed or added, and nothing starts on a broken ledger until `.airlock` is moved aside. Every notification about a run carries `ledger_head`, and `airlock check --head HASH` looks for such a hash in the ledger. A ledger made before this gets its chain the first time a command writes to it. **Update with no run going, and do not go back to an older airlock on the same ledger:** it adds rows with no link, which breaks the chain (#68).

### Fixes

- **No twin outlives its step.** A twin called just as its step ended could be missed, and ran on until it finished or reached its 30-second limit. Now it is ended with its step, or never starts. The harness changes, so base images must be built again (#73).
- **A pool's checkers are shown as they ran.** `airlock report` gives each checker its own token counts, where two at work together used to share one line, and the run page draws them first on the path. Words in the page's left column no longer spill out of their boxes on a narrow window (#77).

## 0.5.0 (20 December 2026)

airlock 0.5.0 makes the hidden tests a regression suite and checks them harder. Each ticket is judged on what earlier tickets delivered as well as its own criteria, and the project's own CI decides by default. New checks ask whether the hidden tests can fail at all: stubs, saboteurs, a judge run with no worker, and a person's verdict where only a person can judge. Agreement runs read less and cost less. The dashboard shows all of this and says what each name means.

**Before the first run on 0.5.0**, read "After updating airlock" in `docs/operating.md`. A lane needs a passing `airlock stubs` run on its hidden tests as they are now. GitHub and GitLab lanes are gated on the project's CI unless `pipelines` says otherwise. The base image and the new reader image must be built again.

### Hidden tests as a regression suite

- **Carried criteria.** A ticket is also judged on the criteria that earlier passed tickets delivered, read from the ledger. A worker is told "Met by earlier work: keep it met." `carry: false` turns it off for a lane. A ticket's `leave_out` with a `because` skips some for one run, and the hidden tests' `retired` list drops them for good (#56).
- **The project's CI decides by default.** A GitHub or GitLab lane that leaves `pipelines` out is a `gate` lane. Set `ignore` (GitHub), or `on_pass`, `skip` or `run` (GitLab), to opt out, and `airlock check` notes it (#56).
- **Carried tests that alone fail stop the run.** The run stops as `carried_suspect`, naming the chunks to agree again, instead of sending the worker round to "fix" a test that may be stale (#56).
- **`by_person`** criteria are judged by a person, never by hidden tests. `airlock judged --lane NAME CRITERION met|not_met LINE` records a verdict (run `verdict-N`), and reports say when the base branch has moved since (#57).

### Can the hidden tests fail?

- **`airlock stubs --lane NAME`** runs the hidden tests against stub programs (run `stubs-N`). Every test must fail on every stub. A ticket lane refuses to start until such a run has passed on the hidden tests as they are now. The refusal says how to run one (#56, #60).
- **`airlock judge --lane NAME [RUN]`** judges the base branch, or a passed run's branch merged into it, on everything delivered so far. It needs no worker and no model (run `judge-N`) (#56).
- **Sabotage.** After a ticket passes, saboteurs each try to break one criterion of the attempt in the smallest way, in a sandbox of their own. Each try is caught, escaped (a weak test) or void. Nothing a saboteur writes is kept, and an escape never blocks delivery. `sabotage` in the lane sets how many and the cost; the engine places the stage (#57).

### Agreement runs

- **Recheck sample.** With `recheck`, a share of the cases the checker did not list is read again anyway. If one differs, the whole chunk is read (#56).
- **Second look** (`relook`). When readers split on a few cases, fresh readers read only those once more before the chunk is handed back (#57).
- **Pooled reading.** `airlock run --lane NAME` and `feedback` take every stale chunk at once in one run (`pool-N`). Readers read the spec once for all of them, and each chunk is still agreed or handed back on its own (#57).
- **Stubs and judge after scenarios.** The scenarios a chunk writes are tried against the stubs at once (a weak one fails the run as `scenarios_weak`). Then, unless the lane says `judge: false`, the base branch of every ticket lane using those hidden tests is judged with them, so you learn what a spec change broke (#56).
- **Larger cases.** `agree.case_kb` (64 to 1,024) and `agree.chunk_kb` (up to 4,096) raise the limits; readers get more turns for larger chunks (#51).

### Cost and reliability

- **Five-minute prompt cache** for every model session; a lane may set `cache: 1h` (#59).
- **Readers get only the tools they need**, and run in an `airlock-reader` image with `jsonschema` pinned. `build-image` now builds it beside the base, and readers refuse to start without it. `agree.image` adds a lane's own layer (#59).
- **`airlock spend`** breaks the last 7 days down by stage and model: sessions, list-price cost, cache hit rate, cache writes, output tokens and failed tool calls (#59).
- **Workers cannot idle on reminders.** Scheduling, push notification and messaging tools are turned off for every worker (#58, fixes #55).
- **A dropped connection is waited out.** It is no longer taken for a disagreement or a failure. The stage runs again fresh once the model's host answers, at most `network.reruns` times; a run whose network does not come back within `network.wait_minutes` stops. Forge calls, pipeline looks and notifications are retried in the same way (#61).
- `airlock meter install` finds the gateway's real config, and a stage where no model call was answered is a fault, not a silent success (#50, fixes #47 and #48).
- The harness ends each scenario's listener thread, so more than about 1,024 scenarios no longer run out of open files (#54, fixes #53).

### The dashboard

- Each run says what kind it is: ticket, agreement, pool, judge, stubs or verdict. "What the names mean", a folded panel on the list and under every run, explains each kind and each role in one line (#62).
- The run list stays usable on a long project. It has one row per ticket or chunk with earlier runs folded, the ten newest per lane first, a totals line per lane and "Running now" at the top. A find box and a filter by latest result narrow it (#62).
- New on the page (#62):
  - the saboteur's tries;
  - criteria the stubs did not prove, and carried_suspect chunks;
  - each pool chunk, its checker, the sample and the second look;
  - verdicts judged by a person;
  - checker and saboteur sandboxes.
- "Waiting for the network" and "The network is back" show a dropped connection (#61).

### Fixed after the release rehearsal

- **A push the forge refuses stops at once** as `push_refused`, saying the branch there has commits the run did not make (an old pull request may hold it). Before, it was retried for 7.5 minutes as a forge that could not be reached, and git's words were cut at their start ("ttps://..."). git's words now keep whole lines from the end, hints left out.
- **Agreed usage errors can become scenarios.** A scenarios template rule may say `may_pass: [STUB, ...]`, and each scenario it writes then carries that list: a scenario may now say for itself which stubs it may pass. Before, an agreed case whose right answer is "exit 2 with a message" rightly passed the `exit-2-stderr` stub, but airlock.yaml's `may_pass` can only name scenarios known beforehand, so the agreement run failed as `scenarios_weak`. The toy's template does this for its usage errors.
- **A pool handed back is explained first.** The explainer now runs before the scenarios of the chunks that agreed are written, so a scenarios failure no longer hides the hand-back, and `airlock feedback` takes the run.
- **No empty round after a second look.** A round that does not agree now ends the agreement loop, instead of running iterations in which nothing is read.
- **Recheck lines agree with each other.** `rechecked: T cases listed and read again, C carried` and `sample: S cases the checker left out read as well`, in the report, `list` and the dashboard.
- `airlock check` notes a lane with `recheck` whose spec folder is not in a git checkout, since recheck then reads every case.
- The report names a closing summary for who wrote it: a reader, the checker, the explainer, the saboteur or the worker.
- The run page's path has boxes for sabotage, recheck, explain and judge, and once a run has ended it shows only the way it went: no "stop: attempts exhausted" on a passed run.
- The toy's hand-written hidden tests are marked `# hand-written:`, so `check` no longer notes them.

### Docs

- The pages are brought up to date with everything above. There is a new "After updating airlock" checklist, getting started now runs `airlock stubs` on the toy, and the ticket and agreement diagrams are redrawn (#60, #49).
- Every package now says 0.5.0. The harness's hash changes, so base images must be built again with `airlock-sandbox build-image`. That also builds the reader image.

### Tried for real

Every feature has tests in the default suite. On 21 December 2026 the release was rehearsed on the toy, on a Mac, as `docs/releasing.md` describes (#65). The sandbox and docker tests: 71 of 72 passed, and the one that failed, on timing, passed when run again alone. The browser tests: 29 passed. Then real runs of: sabotage; carried criteria and `leave_out`; a person's verdict; a pool handed back, explained and answered with feedback; a second look; recheck with its sample; scenarios, stubs and judge; and the project's CI deciding by default, red and then green. The defects the rehearsals found were fixed before the tag (#64). The rehearsals cost $2.75 at API prices.

Not yet tried for real: a connection dropped partway through a run, `carry: false`, `retired`, a `carried_suspect` stop, an agreement case over 64 KB, and a GitLab lane.

## 0.4.0 (14 December 2026)

airlock 0.4.0 adds a third kind of lane, the agreement lane, which works out the hidden tests' expected answers from the spec and writes them as scenarios. A run can now be watched live or replayed, a project's own CI can gate a run on GitHub and GitLab, and an owner can hide that airlock was used at all.

### Agreeing on the expected answers

- **Agreement lane** (`agree` key). Two or more readers each work out the expected result of every case in a chunk from the spec alone, in fresh sandboxes with no repository and web search off. The host compares their answers exactly, as JSON. Agreed answers go to `answers/<chunk>/<run>/agreed.json`; a disagreement hands the run back with `disagreements-<round>.json`. Nothing reaches a forge (#10).
- **Scenarios stage** (`agree.scenarios: {template, holdouts}`). When a chunk is agreed, the host writes one hidden-test scenario per case from a template the owner writes once. No model is asked. Each scenario names the spec by its hash, and `airlock check`, `run`, `resume` and `feedback` refuse hidden tests whose scenarios come from two specs or from a spec that has since changed.
- **Feedback is a spec edit.** `airlock feedback` on an agreement run takes the owner's edit to the spec, adds a dated note to `CLARIFICATIONS.md`, commits both in the spec's checkout (no push), and runs both readers again, so readers and later workers read the same words. A note that names a case id, or a spec with no edit, is refused. It also refuses a note, or a line the edit adds, that quotes any case's input word for word (`agree.quote_min`, default 6 characters) (#39).
- **Re-agree only what changed** (`recheck: {model, usd}`). After a spec edit, a checker gets the spec diff and the chunk's cases (never the old answers) and lists the cases the edit may touch; only those are read again. Any doubt reads every case, and `run --whole` forces it.
- **The disagreement explainer** (`agree.explain: {model, usd}`). When a round does not agree, one more worker reads the spec and the disagreeing answers (readers by number, never by model) and writes a short report on the gap in the spec. It never picks an answer. `airlock explain RUN` runs it again.
- **Reader prompt:** a reader is told to list the spec folder on its own and read every file in it.
- **Skills:** `airlock skills list` and `airlock skills install` copy airlock's Claude Code skills to `~/.claude/skills/airlock-<name>/`. The first is `fix-agreement-spec`, which helps the owner word a spec fix after a hand-back.

### Watching runs

- **`airlock export [RUN] [--html]`** writes a run's whole story as JSON, or as a replay page that opens from disk with nothing loaded from anywhere.
- **`airlock serve`** is a live dashboard at http://127.0.0.1:8470/ (this machine only). It shows every run, follows one as it goes, and reloads the lane file when it changes. Agreement runs show each reader at work; a CI panel shows the pipeline or workflow runs in the forge's own words; ticket text and feedback are shown as Markdown.
- **Run notifications** (`notify` key). A program the owner names is handed a fixed JSON summary of each run started, attempt, run ended and refusal. It can never change a run. `airlock notify --test` sends a made-up one (#9).
- **`airlock spend`** gives spend by lane, from the ledger, for today, the last 7 days and in all. `airlock report` shows the cache hit rate.

### Pipelines

- **Pipeline gate** (`pipelines: gate`). Once every hidden criterion is met, the project's own CI must be green too. A red run sends the worker round again with each failed job's name and log tail, cleaned and capped.
  - GitLab starts a branch pipeline, or the merge request's pipeline once one is open, and judges merged-results pipelines too (#13, #40).
  - GitHub starts nothing: it waits for the workflow runs the push started and judges them once they are quiet.
- `allow_workflows: true` is refused with `gate` on either forge.

### Hiding the tool

- **`footprint`** key (#14): image definitions kept on the host, a neutral base build argument, a branch name template, a plain pull request body, and refused `words` and `criteria` in commits. With any `footprint` key, the worker's commits carry no `Co-Authored-By` trailer.
- `criteria: all` refuses every criterion id of the hidden tests in a commit, not only the gate's. On a plain-body lane with `words` or `criteria`, a ticket that holds one is refused (#41).
- `airlock init --no-contract` writes nothing into the repository.

### Hidden tests and the harness

- **Hidden checkers** (#8): a scenario can judge output by an owner's sealed program, for answers that are a property, not a value.
- **`airlock-harness stubs`** (#12) proves every scenario fails against simple stand-in programs before any good build exists.
- `airlock check` notes scenario files the scenarios stage did not write unless their first line is `# hand-written: <why>`.

### Other changes

- Every pull request's body opens with the size of the change; `review: {max_added_lines: N}` flags a large one (#11).
- **`protected: [paths]`**: a commit that changes one is refused, like CI files.
- The worker is told its sandbox holds the build's image and to run the build itself before it finishes; the project contract says where a tool for checking its own work belongs.
- The spec's `.git` is no longer handed to any sandbox and no longer counts in the spec's hash. A spec folder that is a git checkout gets a new hash once.
- airlock needs git 2.44 or newer; `airlock check` and `run` say so.
- Every package now says 0.4.0. The harness's version is in its source, so a base image built before 0.4.0 must be built again with `airlock-sandbox build-image`.

### Tried for real

A second worked example was run end to end on gitlab.com with this release's features: agreement, scenarios, two tickets, the pipeline gate and the dashboard. It was run again on the release's code on 14 December and passed ($4.26). The GitHub gate and the GitLab merge request pipeline were each tried on the toy.

Not tried: merged-results pipelines on a real GitLab (they need a paid tier), the `docker`-marked tests, and a full base build from the tag. See `docs/interfaces.md` and `docs/operating.md`.

## 0.3.0 (10 December 2026)

airlock can now take its credential from a command, and its base image from the lane file, including one built on a network that intercepts TLS.

- Credential from a command: a lane's `credential` names a `file` or a `command`, never both, for example `command: [security, find-generic-password, -s, airlock-claude, -w]`. The command runs with no shell each time a worker sandbox starts; a failing, empty or slow one stops the run as `misconfigured` without showing anything it printed. `airlock check` never runs it, and now notes a credential file that others than its owner can read (#1).
- Base image from the lane file: a top-level `base_image` (`name:tag` or `name:tag@sha256:<digest>`, optionally with a registry host) is used for every sandbox, check and layer build. airlock never pulls it. With a lane file, `AIRLOCK_IMAGE` is no longer read; it still names the image for the `airlock-sandbox` commands (#3).
- `airlock-sandbox build-image --name NAME [--build-arg KEY=VALUE]...` and a new `airlock-sandbox check-image NAME`, which checks an image's harness by its label and by running the harness inside it.
- Networks that intercept TLS: put the network's authority (`*.crt` or `*.pem`) in `images/extra-ca/` and the build trusts it. The folder is mounted for one step, never copied, and git ignores it. `images/Dockerfile` takes `BASE` and `UV_IMAGE` build arguments, defaulting to the same pinned digests, so a mirror can be used (#4).
- Every package now says 0.3.0. The harness's version is in its source, so a base image built before 0.3.0 must be built again with `airlock-sandbox build-image`.

Not tried: the `docker`-marked tests, a full base build from a tag, and OpenShell starting a sandbox from a digest-form name. See `docs/operating.md` and `docs/interfaces.md` ("The base image").

## 0.2.0 (9 December 2026)

airlock can now deliver to a project on GitLab (gitlab.com or a self-hosted host), through `glab` on the host.

- Lane file: `repo: {forge: gitlab, host: gitlab.example.com, name: group/sub/project, base: main}`; `host` defaults to gitlab.com.
- Merge requests: opened ready on a pass, `Draft: [not passing] ...` on a hand-back, carried on by `airlock feedback`.
- Pipelines (`pipelines: on_pass`, the default): pushes carry `ci.skip`; on a pass airlock makes sure one pipeline has run for the final commit. Opening a merge request starts the project's own merge-request pipeline if it has one, a handed-back draft's too.
- A worker's commit that changes the CI configuration is refused, as on GitHub.
- `airlock check` says what the project's pipelines would run.

Tried for real on gitlab.com: a pass, a hand-back and feedback. Not tried: a self-hosted instance, an older GitLab, a pipeline whose jobs really execute. See `docs/interfaces.md` ("Pipelines on GitLab") and `docs/trying-it-at-work.md`.

## 0.1.0 (8 December 2026)

The first documented release.

- A README, a page for each kind of reader, and five diagrams: start at the README.
- `airlock feedback`: a run that was handed back carries on, on the same branch and pull request.
- A run that cannot pass is handed back as a draft pull request with the counts, their trend and what the worker found unclear.
- CI on every push: the default suites, the two documentation checks and a secret scan.

What was learned, with the figures: [docs/results.md](https://github.com/floyda/airlock/blob/v0.1.0/docs/results.md).
