# Operating airlock

For whoever runs airlock day to day: after this page you can write a lane file, pick the command for each moment of a run, set its budgets, read the pull requests it opens, and deal with a run that stops.

It assumes [Getting started](getting-started.md) is done. Worker, sandbox, hidden tests, gate, repair loop, iteration, handed back and round are explained in [How airlock works, and why](how-it-works.md); every format is in [Interfaces](interfaces.md).

## The lane file

A lane file holds lanes ([Getting started](getting-started.md#point-the-toy-lane-at-your-repository) says what a lane is) and the graphs they follow. The toy's `toy` lane, from `examples/toy/lanes.yaml`, with the repository and commit identity as placeholders and a note on each setting:

```yaml
version: 1
lanes:
  toy:
    repo:       {forge: github, name: <owner>/<repo>, base: main}   # or forge: gitlab, or forge: local (a bare repository's path)
    commit:     {name: airlock worker, email: <a no-reply address>} # who the worker commits as
    spec:       spec                       # a host folder copied into each worker's sandbox; never the repository's own
    holdouts:   holdouts                   # the hidden tests; copied only into the test sandbox
    build:      {command: "sh build.sh", built_dir: out}            # optional max_mb, 200 by default
    tickets:    tickets                    # the folder of ticket files
    credential: {kind: subscription, file: ~/.config/airlock/claude-token}   # or kind: api_key; none: no model
    # or a command that prints the secret, in place of file:
    # credential: {kind: subscription, command: [security, find-generic-password, -s, airlock-claude, -w]}
    budgets:    {iterations: 4, ticket_usd: 2.00, stage_minutes: 30}   # see "Budgets and the meter"
    graph:      default                    # the graph of stages, under graphs:
    # optional: images, packages and lock (see the project contract); web_search: false
    # review:   {max_added_lines: 1500}      # optional: a note in the pull request when a change adds more lines
    # protected: [build.sh]                  # optional: paths a worker's commit may not change
    # carry:    false                         # optional: judge each ticket on its own gate alone (default true)
    # sabotage: {model: claude-sonnet-5-5, usd: 0.40, sample: 2}   # optional: try to break a passed attempt
    # lessons:  {file: lessons.md, model: claude-sonnet-5-5, usd: 0.30}   # optional: your advice to every ticket worker, and a model that suggests more
    # quality:  {guidelines: docs/guidelines.md, size: {files: ["src/**"], file_lines: 800}, review: {model: claude-opus-5-5, usd: 0.50}}   # optional: what tests cannot see
    # cache:    1h                            # optional: Claude Code's one-hour prompt cache (default 5m)
```

Paths are relative to the lane file. A credential `command` is run with no shell each time a worker starts, and what it prints is the secret; `check` only looks its program up on `PATH` and never runs it ([a lane file](interfaces.md#a-lane-file)). `images`, `packages` and `lock` are explained in [the project contract](project-contract.md).

**A GitLab project**, on gitlab.com or an instance of your own: `repo: {forge: gitlab, host: gitlab.example.com, name: group/sub/project, base: main}`. `host` is `gitlab.com` when left out. The host needs `glab`, logged in to that host (`glab auth login --hostname gitlab.example.com`); `check` says so if it is not. No GitLab credential enters a sandbox. `pipelines` says what runs on the instance's runners:

| `pipelines` | What runs |
|---|---|
| `on_pass` | Pushes start none. Opening the merge request starts the project's own merge-request pipeline if it has one, a handed-back draft's too. On a pass airlock makes sure one pipeline has run for the final commit, and the pull request's body gives its address or why none was started (or that it is not known) |
| `skip` | Pushes start none, and airlock starts none; opening the merge request still starts the project's own merge-request pipeline if it has one |
| `run` | A pipeline at every push, as GitLab does by default |
| `gate` (default) | Pushes start none. At every attempt that meets every criterion airlock runs the project's pipeline for the ticket's branch and waits for it (`pipeline_minutes`, default 30): a branch pipeline until the merge request is open, then the merge request's pipeline, which may be a merged-results one; a red one sends the worker round again with the failed jobs' names, stages and log tails. The graph needs a `pipeline` stage: use the `gate` graph `airlock init` writes. The first round's branch pipeline skips jobs kept for merge requests only, so run those on branch pipelines too. airlock never retries a job: retry a flaky one yourself, then resume |

`on_pass`, `skip` and `run` never fail a run: `check` notes this, and a passed run's report says it was delivered without waiting for the project's own CI. Whatever the rule, a pipeline runs the worker's build and test scripts with what the project gives it; [Pipelines on GitLab](interfaces.md#pipelines-on-gitlab) has the detail.

**A GitHub repository with `pipelines: gate`**, the default when `pipelines` is left out: `repo: {forge: github, name: owner/project, base: main, pipelines: gate}`, with the `gate` graph. A repository with no CI says `pipelines: ignore` and uses a graph with no `pipeline` stage; `check` then notes that the project's own CI does not decide a pass. airlock starts nothing on GitHub: the repository's own workflows that run `on: push` already run at every push, and at every attempt that meets every criterion airlock waits for the runs that push started and judges them once every run has ended and no new one has come for 30 seconds, so that late runs are seen. Green delivers, with one `Pipeline:` line per run; red sends the worker round again with each failed job's name, workflow, failed step and log tail. Actions must be on, and a workflow must run on a push to `ticket/**` branches. Jobs kept for `pull_request` do not run before delivery, so run them on push too. A commit message with `[skip ci]` makes no runs and stops the run. The `gh` login needs `repo`, or Actions: read on a fine-grained token. [The pipeline gate on GitHub](interfaces.md#the-pipeline-gate-on-github) has the detail. Keep the lane file, tickets, specification and hidden tests outside the project's repository. Every rule is in [A lane file](interfaces.md#a-lane-file).

**A base image from a registry.** By default every sandbox starts from `airlock-base:dev`, built on this machine with `airlock-sandbox build-image`. A team that builds its own base, for example one that adds its own certificates or tools, names it at the top of the lane file:

```yaml
version: 1
base_image: registry.example.com/owner/airlock-base:1
lanes:
  ...
```

airlock never pulls it. Pull it yourself (`docker pull registry.example.com/owner/airlock-base:1`), then run `airlock-sandbox check-image registry.example.com/owner/airlock-base:1`: it must say the image holds this checkout's harness, both by its label and by the harness run inside it. To build such an image here instead, run `airlock-sandbox build-image --name registry.example.com/owner/airlock-base:1`, adding `--build-arg KEY=VALUE` for any argument the build needs. Once there is a lane file, `AIRLOCK_IMAGE` is not read: the base is the lane file's `base_image`, else `airlock-base:dev`. `AIRLOCK_IMAGE` names the image only for the `airlock-sandbox` commands, so `build-image` run with it set and no `--name` builds an image the engine will not look for unless the lane file names it ([the base image](interfaces.md#the-base-image)).

**Building the base image on a network that intercepts TLS.** Some networks replace public certificates with their own, and the build then fails at the certificate check. Two things are needed. Inside the build: put the network's certificate authority, as a `*.crt` or `*.pem` file, in `images/extra-ca/`. The build adds it to the image's system store straight after `ca-certificates` is installed, and points uv and Node (so npm) at that store while the image is built; those two settings are for the build's steps only, and the finished image's environment is not changed. The authority stays in the finished image's system store, so curl, git and Python in a sandbox trust it too. Only `*.crt` and `*.pem` files holding a certificate in PEM form are read; the build names any other file in the folder as not taken, and goes on. A file holding a private key stops the build. Put only the authority's certificate there, never its key. The build mounts the folder for the one step that reads it and never copies it, so nothing from it reaches a layer, and a refused build leaves nothing behind. The mount needs BuildKit, Docker's default builder: a build with `DOCKER_BUILDKIT=0` set stops at that line. Git ignores everything in that folder but `.gitkeep`, so a certificate cannot be committed by accident. In the Docker daemon: the daemon, not the build, pulls the base image and the uv image, so the Dockerfile cannot fix those pulls. Either make the daemon trust the network's authority (on the machine that runs Docker, as its documentation for your platform says), or pull through a mirror the network allows, naming it with `--build-arg BASE=mirror.example.com/...@sha256:<digest>` and `--build-arg UV_IMAGE=mirror.example.com/...@sha256:<digest>`; give the same digests as the Dockerfile's defaults. Both are settings on that machine, and airlock does not make them. A build with no arguments and an empty `images/extra-ca/` starts from the same pinned images as before.

**The gateway on a network that intercepts TLS.** The image is not the only thing that must trust the network's certificate authority. Every model call from a sandbox goes through OpenShell's network supervisor, which ends the sandbox's TLS connection and opens its own to the model host. The supervisor trusts the public roots and whatever is in the gateway configuration's `additional_ca_bundle`:

```toml
[openshell.supervisor.network]
additional_ca_bundle = "~/.config/openshell/<bundle>.pem"
```

On a network that intercepts TLS, that bundle must hold the authority that signs the intercepted chain for the model host. An authority in `images/extra-ca/` but not in this bundle does not help: the connection fails in the supervisor, before the sandbox sees it. Put the setting in the file the gateway actually loads, which may not be the one you expect: the gateway names it in its log at start-up, on the line `Gateway configuration loaded from base file and drop-in configs files=[...]`. Then restart the gateway (`brew services restart openshell` for a Homebrew service). Its log then says `Network supervisor additional destination trust configured` with one more certificate than before. To check the bundle from the host, `openssl s_client -connect api.anthropic.com:443 -CAfile <the bundle>` must end with `Verify return code: 0 (ok)`. Without it, sandboxes start, but every model call fails, and a stage can end with `$0.00` spent. The gateway's configuration is a setting on that machine, and airlock does not make it.

**A ticket** is a Markdown file: a header with `id`, `title` and `gate` (the criteria it adds), then a body the worker is given as written. The next ticket is the first file, in name order, with no run on that lane, after the last one the ledger shows as delivered: a ledger can be newer than a lane's first tickets, so those before it are taken as done, and run only when named. A run is judged on its ticket's `gate` and on every criterion an earlier passed ticket of the same product delivered, so the hidden tests are a regression suite; `leave_out: [AC-07]` with `because: <one line>` in a ticket's header sets carried criteria aside for that one run, and `carry: false` on the lane turns carrying off ([A ticket](interfaces.md#a-ticket)).

**Before a ticket lane's first run, and after any change to its hidden tests**, the stubs must have passed on them as they are now: `check` and `run` refuse otherwise. An agreement lane's `scenarios` stage does it for the scenarios it writes, once no chunk from an older spec is left in the folder; after writing or changing hidden tests by hand, run `airlock stubs --lane NAME`, which tries them in a test sandbox with no network ([Stubs before a ticket is judged](interfaces.md#stubs-before-a-ticket-is-judged)).

**A graph** is the fixed path a ticket takes ([A graph](interfaces.md#a-graph)). Use the one `airlock init` writes: its `hand_back` stage opens a draft pull request when a run does not pass. The toy's graph has none, so a failed toy run opens nothing. The model is chosen in the graph, by the `implement` stage's `model` setting (`claude-sonnet-5-5` in both).

**An agreement lane** works out the hidden tests' expected results, with no repository and no tickets ([what it is for](how-it-works.md#an-agreement-lanes-round)). It takes only `agree`, `credential`, `budgets` and `cache`. The toy's, `agree-tests` in `examples/toy/lanes.yaml`:

```yaml
  agree-tests:
    agree:
      spec:    spec                        # the same host folder a build worker is given
      cases:   agree/cases                 # a folder of chunks, each a folder of case files (inputs only)
      answers: agree/answers               # agreed answers and reports are written here, on the host
      format:  agree/answer.schema.json    # the shape of one answer, as JSON Schema
      readers: [{model: claude-sonnet-5-5}, {model: claude-opus-5-5}]   # two or more, side by side
      # scenarios: {template: agree/scenarios.yaml, holdouts: holdouts}  # write each agreed chunk's scenarios
      # writer: {model: claude-sonnet-5-5, usd: 1.00, format: agree/case.schema.json}  # with scenarios: write cases first
      # explain: {model: claude-sonnet-5-5, usd: 0.50}                   # explain a handed-back round
      # recheck: {model: claude-sonnet-5-5, usd: 0.30}                  # after a spec edit, read only touched cases
      # relook: {max: 10}                                               # fresh readers read split cases once more
      # image: agree/readers.Dockerfile                                 # tools of your own on airlock's reader layer
      # judge: false                                                    # with scenarios: do not judge the ticket lanes after
    credential: {kind: subscription, file: ~/.config/airlock/claude-token}
    budgets:    {ticket_usd: 2.00, stage_minutes: 30}
```

For quick feedback on the quality of a specification, above all after an edit, run the `review-spec` skill in your own Claude Code: one model reads all of it and reports what is missing, contradicting, left behind by the edit, repeated or not needed. It changes nothing without your yes. In two real tries it found 3 of 6 missing rules each time, so it never stands in for the two readers.

With `writer` set, `airlock run --lane agree-tests` first has a model in a sandbox write cases, inputs only, for each criterion with fewer than 10, in a run called `case-writer-<n>`; `airlock report` then gives the count for each criterion and names those with too few ([A writer of cases](interfaces.md#an-agreement-lane)).

After an edit to a specification with more than 120 older tests, `airlock check` lists each edit that has no entry in the marks, `marks.json` beside the cases. The `write-marks` skill has Claude write them. The run then picks the older tests to check by [the map of marks](interfaces.md#the-map-of-marks), which can take a wide change from a checker a chunk to a few. Without marks nothing breaks: every older test is checked. The map turns itself on; `recheck: {..., map: off}` turns it off.

`airlock run --lane agree-tests` takes every chunk not yet agreed, and every chunk agreed on an older spec, as one run, a pool, so each reader reads the specification once for all of them; name a chunk to run that one alone. With `recheck`, every chunk is checked first, and the cases left to read are shared among as few readers as hold them, up to 300 cases each. One run then pays for all the checkers (at most `recheck.usd` a chunk) and the readers, so give `ticket_usd` room for both. A run that agrees writes `answers/<chunk>/<run id>/agreed.json`, and with `scenarios` the chunk's scenarios. One that does not is handed back with a report of each case, and with `explain` an account of why the readers differed; `airlock report RUN` prints both. Edit the specification in place, leave the edit uncommitted, and write a short note of what changed and why; `airlock feedback RUN FILE` adds the note to `CLARIFICATIONS.md` in the spec folder, commits the edit and the note together in the spec's checkout (it never pushes), and starts fresh readers on every case of the chunks handed back. Any spec edit leaves the other chunks' answers from another spec, and `check` lists them to agree again; the feedback round reads them too, and a plain `airlock run --lane agree-tests` takes any left. With `scenarios` set, an agreed chunk's scenarios are tried against the stubs at once, and then, unless the lane says `judge: false`, the base branch of every ticket lane using those hidden tests is judged with them, so you learn what a spec change broke. With `relook` set, a round that splits on a few cases has fresh readers read only those before the chunk is handed back. With `recheck` set, a run that takes such a chunk, named or in a pool, first asks one checker which cases the change could alter, reads only those again with a 10% sample of the rest, and carries the rest unless the sample differs; `--whole` reads every case, as you should before a release. Every rule is in [An agreement lane](interfaces.md#an-agreement-lane).

## The commands

Each takes `--lanes FILE` (default `./lanes.yaml`). `RUN` is a run id such as `T-001-1`.

The host needs git 2.44 or newer. airlock runs git with `--no-lazy-fetch`, so that a repository's promisor settings can never make git run a command, and older git does not know that flag. `check` says so first when git is older, and that it left out what such a git cannot answer; a run checks the same list before it starts (shown by `test_checks.py`). The test suite skips the tests that need git on such a machine, with the same reason.

| Command | When to use it |
|---|---|
| `check` | After any change to a lane file, ticket or image, and before a run. Starts nothing. `--head HASH` looks for a hash from a notification, an export or a report in the ledger's chain |
| `features` | After updating airlock, and now and then: every optional setting of each lane, whether it is on, and what it does. Starts nothing |
| `init DIR --lanes FILE` | Once per project: the skeleton into `DIR`, the lane file and `tickets/` at `FILE`, outside it |
| `images --lane NAME` | Before a lane's first run if it names `images`, and after a change to them is merged |
| `run --lane NAME [TICKET]` | To run the lane's tickets one after another: it waits for each pull request to be merged or closed and starts the next, until something needs you ([Leaving a lane running](#leaving-a-lane-running)). `--once`, or naming a ticket, is one run; `--quiet` prints only the results; on an agreement lane with `recheck`, `--whole` reads every case of the chunk |
| `stop --lane NAME` | To end an `airlock run` that is following the lane, from any terminal: after the run in flight, or at once while it waits. `--now` stops the run in flight too |
| `watch [RUN]` | To follow a run from another terminal; Ctrl-C leaves the run alone |
| `status [RUN]` | Where a run is, its cost so far, and what it needs if it stopped |
| `list` | Every ticket in every lane and the state of its latest run |
| `report RUN` | Time, tokens and cost per stage and iteration, faults, and the pull request |
| `resume RUN` | After a stop is dealt with, or a run was cut short (Ctrl-C, a closed terminal, a crash). An agreement run that reached its limit is carried on with `--usd N`, its new limit in all |
| `allow RUN --usd N` | To let an agreement run that is going spend up to `N` dollars in all, when airlock says it is near its limit |
| `feedback RUN FILE` | To answer a run that ended with a pull request, or a handed-back agreement run; it carries on in a new round |
| `spend` | What each lane spent, today, over the last 7 days and in all, from the ledger |
| `stubs --lane NAME` | After writing or changing a ticket lane's hidden tests by hand: tries them against stub programs in a test sandbox and records the pass that `run` needs |
| `judge --lane NAME [RUN]` | To see what the hidden tests say of the base branch now, or of a passed run's branch merged into it, with no worker and no model; `list` says when a passed run needs it |
| `explain RUN` | To run a handed-back agreement run's explainer again, for example on another model |
| `export [RUN] [--html]` | To keep or show a run later: its story as JSON, or as a page that opens from disk |
| `serve [--lanes FILE]...` | To watch runs in a browser on this machine, as they go |
| `notify --test --lane NAME` | To try the lane file's notification receiver with one made-up event |
| `judged --lane NAME CRITERION met\|not_met "LINE"` | To keep a person's verdict on a criterion listed under `by_person`; reports then say where each one stands. It counts for that lane only; `--also-lane NAME` counts it for another lane of the same repository too |
| `--version` | To see airlock's and the harness's versions, and the harness's hash that base images must be built for |
| `skills list`, `skills install` | To see and install airlock's Claude Code skills for the owner, such as `operate`, `review-spec`, `fix-agreement-spec`, `write-marks`, `record-verdict` and `add-lesson` |
| `meter ...` | The optional spend meter (below) |

`run`, `resume`, `judge` and `stubs` exit 0 when the run passed, 1 when it failed, 2 when it stopped for a person or could not start.

A lane waits for review: `run` starts nothing while another of its tickets has a passed or handed-back run with an open pull request, since the next ticket builds on reviewed work.

## Leaving a lane running

`airlock run --lane NAME` keeps going after its first run; a script that needs it to return after one run must say `--once`. Between runs it waits with no model, so waiting costs nothing and needs no Claude session. It starts the next ticket once you have merged or closed the last one's pull request, reads any chunk not yet agreed, and waits out the usage limit and the meter's daily limit. It ends when something needs you: a hand-back, a failure, a fault, or a pull request left open longer than `budgets.follow_hours` (24 hours unless the lane says otherwise). It never merges. Every rule is in [Following a lane](interfaces.md#following-a-lane).

To leave it running after the terminal closes, start it in the background with its output in a file:

```
nohup airlock run --lanes factory/game/lanes.yaml --lane game > follow-game.log 2>&1 &
```

The machine must stay awake: while it sleeps, nothing runs, and the wait goes on when it wakes. To end it, from any terminal:

```
airlock stop --lanes factory/game/lanes.yaml --lane game
```

The dashboard shows what a followed lane is waiting for, with that line to paste, and the lane file's `notify` receiver is told when it begins to wait and when and why it ends. The meter, its daily limit and each lane's budgets hold for every run it starts, but no budget covers all of them together: on a lane with many tickets waiting and someone merging quickly, the daily limit is the ceiling.

## Telling later workers what you have learnt

Each worker starts knowing nothing of the last. When the same thing goes wrong on ticket after ticket, write it down once: add `lessons` to the lane and put short, plain advice in the file it names, such as "Run the formatter before you commit". Every later ticket worker of the lane is given it. Say how to work on the project there; what the product should do belongs in the specification.

When something has happened on two or more tickets, airlock has a model draft a few lessons after the run, for at most `lessons.usd`, and leaves them in `.airlock/lessons-suggested.md`. `airlock report`, `list` and the dashboard say how many wait. No worker sees them. Copy across what you agree with, in your own words if you like, and delete what you have dealt with; the `add-lesson` skill does this with you.

airlock refuses lessons that name a criterion or a scenario, or quote a hidden test. It cannot see a hidden test's detail put another way, so do not write one down. The whole rule is in [Lessons](interfaces.md#lessons).

## After updating airlock

From 0.6.0, `airlock run --lane NAME` follows the lane. Add `--once` to any script or runbook that expects one run.

After `git pull` in the clone, with no run going:

1. `uv sync`, so the commands run the new code.
2. `uv run airlock check --lanes FILE` for each lane file. It says what else the new code needs, one line each, and `run` starts nothing until those lines are gone. The usual ones:
   - the base image holds another harness: `uv run airlock-sandbox build-image` (with `--name` if the lane file names a `base_image`). It builds airlock's reader layer on it too. Then `airlock images --lane NAME` for each lane with `images`, and for each agreement lane with `agree.image`, since those layers are built on the base;
   - a ticket lane's hidden tests have no passed stubs record: `airlock stubs --lane NAME`;
   - the ledger's chain is broken: see [below](#when-the-ledgers-chain-is-broken);
   - a GitHub or GitLab lane that leaves `pipelines` out is a `gate` lane, and needs a graph with a `pipeline` stage: use the `gate` graph, or say `pipelines: ignore` (GitHub) or `on_pass` (GitLab) if the project's CI should not decide.
3. `uv run airlock skills list`: install any skill it says is missing or not current with `airlock skills install`.
4. `uv run airlock features --lanes FILE` for each lane file. New settings come switched off, so this is how a lane gets them. Turn on what you want, then move the line `reviewed: X.Y.Z` at the top of the lane file on to the release it names (add the line if there is none). `check` then notes it when a later release has newer settings than that ([Settings a lane does not use](interfaces.md#settings-a-lane-does-not-use)).
5. With the meter installed, `airlock meter status` says when its code has changed since it started. Install it again (`airlock meter install`) when no run is in flight ([the spend meter](meter.md)). From 0.6.0 an agreement lane with `cap: meter` starts nothing until you have: its two readers spend at the same time, and an older meter cannot tell them apart.

What changed in each release is in [the changelog](../CHANGELOG.md). How a release is tried before it is tagged is in [Rehearsing a release](releasing.md).

## Budgets and the meter

| Budget | Limits | When reached |
|---|---|---|
| `iterations` | Passes through the repair loop, per round | The loop ends; the graph hands back or fails |
| `ticket_usd` | The ticket's spend, across rounds and resumes | You are told at 80%, and can allow it more. At the limit the worker is stopped, its work is kept and tested, and the ticket is handed back as a draft that says how to carry it on ([When a ticket reaches a limit](interfaces.md#when-a-ticket-reaches-a-limit)). An agreement run keeps what its readers finished |
| `auto_raise` | With `true`, `ticket_usd` is what a ticket is expected to cost, and `hard_usd` its limit | You are told at 80% of `ticket_usd`, and the ticket goes on |
| three attempts without progress | A ticket that goes round in circles, on every lane | The ticket ends as stuck, handed back with what was seen |
| `stage_minutes` | Each stage's time | A worker is stopped and its work collected; a build over time is a failed build, and the worker is told; a test over time is `sandbox_failed` |
| `cap` | Who holds the hard cap: `engine` (default) or `meter` | |
| `hard_usd` | With `cap: meter`, where the meter refuses; 1.5 times `ticket_usd` by default | The run's calls are refused |

With `cap: engine` the engine counts spend from what Claude Code prints, and stops the worker at `ticket_usd`. Calls already in flight can still finish: `airlock check` prints that margin per lane, about $1.12 a call on `claude-sonnet-5-5`. A second program in the sandbox that calls the model and reports nothing is not counted at all until the stage's time limit: in a scripted test against a stand-in model it spent $10.15 in 64 seconds against a $0.50 budget ([the measured margins](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#the-measured-margins)).

With `cap: meter` the spend meter at the OpenShell gateway counts every call, refuses a ticket at `hard_usd`, keeps a daily limit across lanes, and can tell you when all lanes together [spend unusually fast](meter.md#the-burn-rate). Installing it changes the gateway's configuration; [the spend meter](meter.md) says what it costs to rely on and how to undo it.

## Reading a pull request airlock opened

The body gives the ticket; `## Verdict`, each gate criterion `met` or `not met (F of N checks fail)`, a check being one scenario; the iterations, time and cost of the whole run; the commit of the specification the last worker was given; after feedback, `## Feedback from the owner`; `## For the reviewer`, always: the lines the change adds and removes in how many files, with a note when it adds more than the lane's `review` size (`max_added_lines`; only a note, never a gate, and a sign to split the tickets not yet run), then when an image definition changed, and on a lane with a lock file, whether it changed; and the worker's summary, quoted as its own words, not checked. On a lane with a reviewer, `## Findings still open` comes before all of that when there are any, and `## Review notes`, `## Found and put right`, `## Disputed` and `## Found elsewhere in the project` come after it.

A passed run opens a ready pull request under the ticket's title. A run that did not pass, on a graph with `hand_back`, opens a **draft** titled `[not passing] <id>: <title>` (`[not finished]` when a limit cut its work short) at the last commit collected, with `## Why this needs a person`: every attempt used, no new commit twice running, three attempts that brought it no further, or the cost limit reached; the failing checks after each tested attempt (`6, 5, 4`); and, where that count fell and then stalled, a note that the specification is often unclear where criteria still stand. The worker's summary says what it found unclear.

airlock rewrites the title and body each round (edits to them are lost, comments kept), and the time shown includes waits. A draft holds the lane like a passed run. To answer it, see [Your project](your-project.md#giving-feedback).

On a lane with `footprint: {body: plain}` the body names neither airlock nor the worker: `Acceptance: passed (N of N).` or `Acceptance: not passing (M of N met).` in place of the table, `Attempts tested: N.` in place of the counts, the summary under `## Notes from the author`, no closing line, and a draft titled `Draft: <id>: <title>`. The table is in `airlock report`.

## Trying airlock on a product that must show no sign of it

Set `footprint` on the lane ([the lane file](interfaces.md#leaving-no-trace-of-the-tool)): `images: host` with the definitions beside the lane file (`airlock init --no-contract` writes the lane file that way and nothing into the repository), a `branch` template, `body: plain`, and `words` with `criteria: true`. Give the lane's `commit` a name and email the team would use. With any `footprint` key set, the worker's Claude Code adds no `Co-Authored-By` trailer to its commits, and `airlock check` refuses a ticket whose text would put a criterion id or a refused word in a plain body. To keep the ids of later tickets out of commits too, give every id a prefix such as `AC-` and list it in `words`; for ids with no prefix, `criteria: all` does it when the specification names every id ([the lane file](interfaces.md#leaving-no-trace-of-the-tool)). What is left is outside airlock: `gh` and `glab` send their own user agents, and the forge's own records (who pushed, from where) are the forge's.

## Notifications

A run that stops mostly waits for a person who does not know they are needed. A lane file can name a program to be told of each run started, each attempt, each run ended, each refusal and each agreement run near its limit ([Run notifications](interfaces.md#run-notifications)):

```yaml
notify: {command: [notify/hook]}
```

The program gets one JSON object on standard input and has 10 seconds. One that posts to a service should queue the event and return, and do its own retries: airlock tries each event once and keeps no queue. Delivery is at least once (a resumed run sends `run_started` again), so order by `seq` and drop repeats. A failure is a `notify_failed` event in the ledger and never changes the run. Try a receiver with `airlock notify --test --lane NAME`, which writes nothing to the ledger.

Keep the program outside the project's repository: `airlock check` refuses one in `.airlock`, a spec folder, hidden tests, a tickets folder or a credential's folder. A program kept in the product's repository runs whatever is merged there.

What is sent is fixed and small: ids, the ticket's title, counts, codes, the pull request's address. Never a scorecard's content, a build log, a fault's detail, the worker's words, the ticket's body or the owner's feedback.

## Replays

To show someone how a run went, write it to one file:

```
airlock export T-001-1 --html --out replay.html
```

The page opens in a browser from disk and loads nothing from anywhere. It plays the run back step by step: the path through the graph, each attempt and the criteria it met, the pipeline, the owner's feedback, what the worker did, and the time and spend. Inside the chamber shows the worker's own words as paragraphs, a dimmed mark where it thought, and each command in plain words (runs, reads, edits) with ok and a line count after it, or the start of the error when it failed; never a working command's output. Longer text (the ticket, the summary, the feedback) is folded away until asked for. Without `--html` the file is the JSON the page reads ([Replays](interfaces.md#replays)).

An export holds more than a notification: the ticket's body, the owner's feedback and the worker's summary, all three already in the pull request. It never holds anything of the hidden tests but the counts a worker sees, nor a log or a fault's detail. It is not written over a file or among the run records, the hidden tests, the tickets, the spec or a credential's folder, and nothing is written if the lane's credential is in it. Check it before you send it on all the same: it is the ticket's words and the worker's.

## Watching a run in the browser

Start the dashboard beside the lane file, or name each lane file to show:

```
airlock serve
airlock serve --lanes lanes.yaml --lanes agree.yaml --port 8470
```

Open the address it prints, `http://127.0.0.1:8470/`. The first screen lists every run, lane by lane, running ones first. Choose one to watch it: the same page as a replay, growing as the run goes, with a lamp that says whether it is live. Step back to look at an earlier step; step to the last one to follow again. A run already ended plays back as a replay does. Ctrl-C stops the server and leaves every run alone.

It answers only on this machine and only reads. A browser keeps at most six connections to one address, so follow up to about five runs at once from one browser. To show a run to people in a room, share your screen; nothing is served beyond this machine ([The live dashboard](interfaces.md#the-live-dashboard)).

## When a run stops

A fault is something other than the work failing; each kind has one fixed response ([Faults](interfaces.md#faults)). A fresh worker or a retry happens by itself. After a stop, deal with the cause and run `airlock resume RUN`. A fail ends the run.

| Kind | Response | What to do |
|---|---|---|
| `worker_lost`, `worker_crashed` | Fresh worker, twice a run between them | Nothing; a third stops the run |
| `sandbox_failed` | Retried twice, then stop | Check `openshell status`; resume |
| `forge_unreachable` | Stop, after three retries | Check the network and `gh auth status` (`glab auth status --hostname HOST` for GitLab); resume. On GitLab it also stops a run whose project settings cannot be read |
| `login_rejected` | Stop | The token, or the forge's login, was refused; renew it; resume |
| `push_refused` | Stop, never retried | The forge turned the push down. Most often the ticket's branch on the forge has commits the run did not make: close the old pull request that holds it and delete the branch, then resume |
| `usage_limit` | Stop | Resume once the model's limit resets |
| `holdouts_faulty` | Stop | Read `harness.log` in the run's folder; fix the tests or rebuild the image; resume |
| `secret_in_repo` | Stop | The credential is in the worker's commits; replace it before going on |
| `misconfigured` | Stop | Fix what the lane names; `airlock check`; resume. Under `pipelines: gate` it also stops a run whose project starts no pipeline for the ticket's branch, or on GitHub a run whose push started no workflow runs (Actions off, no workflow on push for the branch, or a commit message that skips CI) |
| `pipeline_unfinished` | Stop | Under `pipelines: gate`: look at the pipeline (on GitHub, the workflow runs); once it has finished, or after retrying a flaky job yourself, resume. Resume asks about the same pipeline, or the same runs. On GitHub a refused call may mean the `gh` login lacks Actions: read |
| `budget_spent`, `over_budget` | Fail, with the work kept | `airlock resume RUN --usd N` carries it on: a ticket from the work on its branch, an agreement run from what its readers finished. `N` is the most it may spend in all, and at most `hard_usd`. Or split what is left into new tickets |
| `model_unreachable` | Stop | No model call from the sandbox was answered, while this machine can reach the model's host. Check the gateway's network and trust settings (on a network that intercepts TLS, its `additional_ca_bundle` must hold the network's certificate authority), restart the gateway; resume |
| `model_refused` | Stop | The model declined to do the ticket. Resume to try once more, or read what the ticket asks for, reword it or name another model in the graph, and run it again |
| `review_refused` | Fail, handed back as a draft titled `[not reviewed]` | The reviewer's model declined to read a change that met every criterion. Read it and merge it yourself, or name another model under `quality.review` and run the ticket again |
| `connection_lost` | Wait up to 15 minutes for the network, run the stage again; twice a run, then stop | Nothing while it waits. After a stop: once the connection is back, resume |
| `writer_failed` | Run again once, then stop | The model that writes an agreement lane's cases gave none that can be used. Look at its trajectory in the run's folder and at `writer.format`, then run the lane again; or write the cases yourself and take `writer` out |
| `reader_failed` | Read again once, then stop | A reader wrote no answer at all. Look at its trajectory in the run's folder; run the chunk again |
| `meter_unreachable` | Stop | Start the meter; resume |
| `daily_limit` | Stop | Resume tomorrow, or raise the limit |
| `meter_fault` | Stop | Restart the meter; resume |
| `carried_suspect` | Stop | Every hidden test the attempt failed was written from an answer `recheck` carried. Agree the chunks the report names whole (`airlock run --lane AGREE CHUNK --whole`), then run the ticket again |
| `map_wrong` | Fail (an agreement run), then run again by itself | The marks miss a function. The second run checks every older test, so its answers stand. Find the missing function before the next edit |
| `scenarios_invalid`, `scenarios_weak` | Fail (an agreement run) | The hidden tests are as they were. Read `scenarios-problems.txt` or `stubs-problems.txt` in the run's folder; fix the template and run the lane again (`airlock run --lane NAME`): the agreed answers are kept, so nothing is read again. If the reason ends "then also run LANE", run those lanes too: an earlier run of theirs wrote a weak scenario. After a change to a chunk's cases, name the chunk to agree it again |

A worker whose heartbeat went quiet, most often because the laptop slept, gets five fresh workers of its own a ticket before the run stops; it never fails the ticket. Sandboxes left by an engine killed outright are deleted by the next `run` or `resume`.

## When the ledger's chain is broken

`airlock check`, `report`, `status` or the dashboard says the ledger's chain is broken, and names the first row that was changed, removed or added. airlock itself only ever adds rows with their links, so something else wrote to `.airlock/ledger.db`: a person, another tool, or an airlock older than the chain. Nothing starts on that ledger, because later runs are held to what it says was delivered and spent.

A broken ledger is not mended. Put back a copy from before the change if you have one. Otherwise, with no run going, move the whole `.airlock` folder aside, not the ledger alone, since the run folders are numbered by it:

```
mv .airlock .airlock-broken
```

The next command starts a fresh ledger, which knows nothing of the old one:

- run `airlock stubs --lane NAME` again for each ticket lane;
- a ticket no longer carries the criteria earlier tickets delivered, so list the ones it must keep in its own `gate`;
- `airlock run` with no ticket named starts from the first ticket again and follows on from there, so name a ticket until the old ones are out of the tickets folder; `spend` starts from nothing;
- run ids start again from 1, so a ticket run before can meet its old branch on the forge: delete that branch, or give the ticket a new id.

Lane files in the same folder share the ledger, so this is for all of them. Keep the moved folder: it is the record of the earlier runs.
