# Architecture

For a contributor: the map of the code. The three packages and what each owns, the module behind each stage of a run, the ledger, and where each rule of the clean room is kept.

What airlock does, and the seven pictures of it, are in [How airlock works, and why](how-it-works.md); this page does not repeat them. The formats and command lines are in [Interfaces](interfaces.md); why things are as they are is in [Decisions](decisions.md).

## Three packages

The repository is one `uv` workspace with three Python packages. Each has its own tests beside it.

| Package | Folder | Command | Owns |
|---|---|---|---|
| `airlock-engine` | `engine/src/airlock_engine/` | `airlock` | The lane file, the graph and its runner, the stages, the ledger, the forge (GitHub, GitLab or a local bare repository), the watchdog and the spend meter, every word a worker is given (`crossing.py`), every field that leaves the host about a run (`view.py`), the notifications, the export and the live dashboard |
| `airlock-sandbox` | `images/src/airlock_sandbox/` | `airlock-sandbox` | Everything that touches OpenShell: starting and deleting sandboxes, the policies, the worker session, copying files in and out, building the images, the credential's provider, and the scan for the credential |
| `airlock-harness` | `harness/src/airlock_harness/` | `airlock-harness` | Running a project's hidden tests against a built folder and writing a scorecard; sealing the program under test; the fake dependencies (twins) and their broker; running hidden checkers (`checkers.py`); checking that broken builds are caught (`mutants.py`) and that every scenario fails on trivial stub programs (`stubs.py`) |

The engine imports the sandbox package, and of the harness only its loader (`airlock_harness.loader`), which reads a hidden-tests folder and runs nothing: an agreement lane's `scenarios` stage checks the folder with it on the host, without running generators. The sandbox package does not import the harness. The harness runs hidden tests only inside a test sandbox, where it is installed with the image (`images/Dockerfile`). The sandbox package reads the harness's source only to hash it, so that an image can be told apart from the checkout it was built from (`images/src/airlock_sandbox/image.py`).

```mermaid
flowchart LR
    engine["airlock-engine<br/>runs on the host"] -->|"imports"| sandbox["airlock-sandbox<br/>runs on the host"]
    sandbox -->|"openshell command"| gateway["OpenShell gateway"]
    gateway --> boxes["Sandboxes"]
    harness["airlock-harness"] -->|"installed in the image"| boxes
    sandbox -.->|"hashes its source"| harness
```

## One run, stage by stage

`airlock run --lane NAME` is `engine/src/airlock_engine/cli.py`, which calls `control.start`. That loads and checks the lane file (`lanes.py`, `checks.py`), refuses to start while the image is stale or another ticket's pull request is waiting for review, opens a run in the ledger, deletes sandboxes left by a killed engine (`images/src/airlock_sandbox/owners.py`) and hands the lane's graph to the runner. With no ticket named, `follow.py` stands between the two: it starts each run through `control`, then waits with no model for the pull request or a limit, and starts or resumes the next ([Following a lane](interfaces.md#following-a-lane)).

`runner.py` walks the graph that `graph.py` parsed from the lane file. `specs.py` lists each stage's signals and settings; `faults.py` gives each kind of fault its one fixed response (retry, a fresh worker, stop for a person, or fail). A stage the connection dropped is waited out by `network.py`, which looks every 30 seconds for the model's host with a plain connection, and is then run again by the runner from its start ([A dropped connection](interfaces.md#a-dropped-connection)). Every stage is a function in `engine/src/airlock_engine/stages/` that is given the run so far (`context.py`) and returns one signal and an output. The runner records both and routes on the signal.

| Stage | Module | What it does | What it uses |
|---|---|---|---|
| intake | `stages/intake.py` | Reads the ticket, adds the criteria earlier passed tickets delivered to its gate, checks that every criterion in the gate has hidden tests, and records the latest stubs pass | `tickets.py`, `carry.py`, `proof.py` |
| prepare | `stages/prepare.py` | Checks the owner's lessons and keeps the run's copy; makes the host's own clean clone and the ticket's branch; records the image | `lessons.py`, `forge.py`, `gitio.py`, `lane_images.py` |
| implement | `stages/implement.py` | Starts or resumes the worker with the text for this iteration, and watches it | `crossing.py`, `contract.py`, `worker.py`, `watchdog.py`, `prices.py`, `sandboxes.py` → `airlock_sandbox/session.py` |
| collect | `stages/collect.py` | Takes the worker's commits out as one bundle, fetches it into the host's clone, scans it for the credential, refuses CI workflow changes, pushes the branch | `airlock_sandbox/session.py`, `gitio.py`, `airlock_sandbox/guard.py`, `forge.py` |
| validate | `stages/validate.py` | Has the commit built in one sandbox and tested in another | `gitio.bundle`, `airlock_sandbox/launcher.py`, which runs `airlock-harness run --seal` |
| filter | `stages/filter.py` | Reduces the scorecard to the gate's criteria, met or not, and counts; stops the run as `carried_suspect` when every failing test was carried by `recheck` | `crossing.py`, `scenarios.py` |
| pipeline | `stages/pipeline.py` | Under `pipelines: gate` only: for an attempt that met every criterion, runs the project's GitLab pipeline on the ticket's branch, or on GitHub waits for the runs the push started, and gives what crosses from a red one | `forge.py`, `crossing.py` |
| size | `stages/size.py` | With `quality.size` only, placed by the engine at the end of the build loop: counts, in git, the lines of the files the ticket changed, and sends a passed attempt round when one grew over the limit | `filesize.py`, `rounds.py`, `gitio.py` |
| restore | `stages/restore.py` | Run by the engine when no attempt after a round for `size` passed and no review finding is open: one commit puts the passed attempt's files back on the branch, for `filter` and `pipeline` to read again | `gitio.py`, `forge.py` |
| sabotage | `stages/sabotage.py` | With `sabotage` only, placed by the engine before each `deliver` (`specs.placed`): saboteurs try to break a few gate criteria in copies of the attempt, built and tested as `validate` does; reports only | `crossing.py`, `worker.py`, `gitio.py`, `airlock_sandbox/launcher.py` |
| review | `stages/review.py` | With `quality.review` only, placed by the engine at the end of the build loop, after any `size`: one model reads a passed attempt in a fresh sandbox and writes what tests cannot see, and what is at or above the lane's `send_back` risk goes back to the worker; with one still open and no round left, the ticket is handed back. With `send_back: none` it is placed before each `deliver`, after any `sabotage`, and only reports. The same module's `review_whole` reads the whole project just before it, at every so many delivered tickets | `review.py`, `raised.py` (what became of each finding), `rounds.py`, `crossing.py`, `worker.py`, `gitio.py`, `airlock_sandbox/session.py` |
| deliver | `stages/deliver.py` | Opens the pull request, or marks a draft ready. Never merges | `forge.py` |
| hand_back | `stages/hand_back.py` | Opens or updates a draft pull request marked `[not passing]`, saying why a person is needed | `forge.py` |
| draft_lessons | `stages/draft_lessons.py` | With `lessons` only, run by the engine after a run has passed or failed and only when something has now happened on two or more tickets: one worker drafts lessons for the owner. It never changes how the run ended | `lessons.py`, `crossing.py`, `worker.py`, `airlock_sandbox/session.py` |

A joint lane, which builds several repositories and tests them together with no worker, runs `gather`, `assemble` and `verdict` instead (`joint.py`). `airlock judge`, which judges a base branch or a passed run's branch merged into it with no worker, runs `take`, `try_build` and `judgement` (`judge.py`); an agreement lane's `judge` stage starts such runs after its scenarios are written (`stages/judge_bases.py`).

An agreement lane, which works out expected results with no repository, runs a fixed graph of its own (`agreement.py`). With `writer`, a run with one stage comes before it while a criterion has too few cases: `write_cases` (`stages/write_cases.py`), a worker in a fresh sandbox (`airlock_sandbox/session.open_writer`) that writes case inputs, which the host checks as data and puts in chunks of their own. The graph itself: with `recheck`, first `recheck` (`stages/recheck.py`, `format_change.py`), a checker in a fresh sandbox that lists the cases a spec edit could change. With many older tests and marks for the edit (`marks.py`), `map` comes before it (`stages/play_map.py`, `maps.py`): it has the product play the older tests in sandboxes (`airlock-harness trace`, `harness/src/airlock_harness/trace.py`), picks those that ran a marked function, and `pack-1`, `pack-2` and on (`stages/packs.py`) check them in place of a checker for each chunk. The nodes that depend on what was picked are made when the walk gets there (`graph.Later`). Then `read-1`, `read-2` and on (`stages/read.py`), side by side (`graph.Together`, walked by `Runner._side_by_side`, each stage with a context of its own from `Context.beside`), each a reader in a fresh sandbox (`airlock_sandbox/session.open_reader`) holding the spec, one chunk's cases (`agreement_files.py`) and the answer format, then `compare` (`stages/compare_answers.py`), which parses each answer, holds it to the format in a child process and compares the values (`compare.py`), and writes the agreed answers or a report on the host. Which cases a reader is handed is worked out in `sessions.py`: all that the run must read, shared among as few sessions as hold them, one for each iteration of the loop. With `relook`, a round that splits on a few cases reads them again in a second iteration. With `scenarios`, an agreed chunk goes on to `scenarios` (`stages/write_scenarios.py`, `scenarios.py`), which also tries what it wrote against the stubs (`proof.py`), and then, with `judge`, to `judge`; with `explain`, a round that does not agree goes on to `explain` (`stages/explain.py`), one worker in a fresh sandbox (`airlock_sandbox/session.open_explainer`) that writes a report for the owner on the host, before the run is handed back. `airlock explain` runs that stage again by hand (`agreement.explain_again`). A run of several chunks at once is a pool (`pool.py`): each reader is handed every chunk's cases in a folder by chunk, each chunk has its own checker, and `compare`, `scenarios` and `explain` work on each chunk on its own.

`airlock skills` (`skills.py`) copies the owner's Claude Code skills, shipped in `engine/src/airlock_engine/skills/`, to `~/.claude/skills/` or a folder the lane file does not hand to a worker or a reader. It runs nothing.

`airlock features` (`features.py`) prints every optional setting of each lane, from the lane file alone; `check` takes from it the note about settings newer than the file's `reviewed`.

Within one `airlock run`, `scenarios.Batch` holds what its pools wrote, so that the last of them tries the stubs once for all, and a weak test puts it all back; after a spec edit the stubs wait for the run, on any lane, that leaves no chunk from an older spec (`write_scenarios.later`); `agreement._finish` does it when the pools ended early. `airlock stubs` (`proof.py`) runs `airlock-harness stubs` on a lane's hidden tests in a test sandbox and records a pass; `airlock judged` (`person.py`) records a person's verdict on a `by_person` criterion and starts nothing; `airlock spend` (`report.py`) only reads.

`airlock resume` and `airlock feedback` are `control.resume` and `control.feedback`: both read the ledger to find where the run got to and carry it on through the same runner; for an agreement run `resume` goes on in `agreement.resume`. `airlock allow` (`control.allow`) adds one event, the owner's new limit, which the running engine reads. `status`, `report`, `list` and `watch` (`report.py`, `summary.py`, `watch.py`) only read. `export` (`replay.py`) only reads too, and writes one file outside `.airlock`: the run's story, as `view.py` names it, alone or inside the replay page (`viewer/index.html`). `serve` (`serve.py`) only reads as well: a small server on 127.0.0.1 that lists the runs and streams a run's items as `replay.Reader` builds them, a piece at a time, to the same page in live mode.

## Who reads the ledger

Only the commands that drive a run (`run`, `resume`, `feedback`, `explain`, `judge`, `stubs`), `judged` and `allow` write the ledger; every other command, and the dashboard, only reads it. What leaves the host about a run is built in one place, `view.py`, as every word a worker is given is built in `crossing.py`. A dashed line below is "takes its fields from".

```mermaid
flowchart LR
    runner["runner.py and the stages<br/>(run, resume, feedback, explain, judge, stubs, judged, allow)"] -->|"appends events"| ledger[("ledger.db<br/>and run files")]
    runner -->|"after each event"| notify["notify.py<br/>runs your receiver"]
    ledger --> summary["summary.py, report.py, watch.py<br/>(status, report, list, watch)"]
    ledger --> replay["replay.py<br/>a run's story, a piece at a time"]
    replay --> export["airlock export<br/>one file"]
    replay --> serve["serve.py<br/>airlock serve, 127.0.0.1 only"]
    view["view.py<br/>the fixed fields"] -.-> notify
    view -.-> replay
    export --> page["viewer/index.html<br/>the replay page"]
    serve --> page
```

## The ledger

`ledger.py` keeps one SQLite file, `.airlock/ledger.db` beside the lane file, with three tables: `runs`, `events` and `chain`, a hash chain over the other two that shows a row changed, removed or added by anything else ([The chain](interfaces.md#the-chain)). The `Ledger` class can add a run and add an event; it has no way to change or delete one. A run's status, its cost and where it stopped are worked out from its events each time they are asked for (`summary.py`), never stored.

Only appending gives three things. A run can be resumed at the first stage that did not finish, because every finished stage, with its signal and output, is on record (`control.recorded`). A viewer can read while the runner writes, without blocking it. And no stored total can disagree with the events it came from. The events and their bodies are listed in [Interfaces](interfaces.md#the-ledger).

The `.airlock` folder also holds each run's files: clones, bundles, build logs, scorecards and worker trajectories. Scorecards hold detail of the hidden tests, so the folder ignores itself in git (`control.made_home`), and nothing in it is handed to a worker.

## Where each rule lives

| Rule | Where |
|---|---|
| Every word a worker is given is built in one place, from a fixed list | `engine/src/airlock_engine/crossing.py`; the prompts are `engine/src/airlock_engine/prompts/` |
| Nothing of a scorecard goes on but ids, verdicts and counts | `stages/filter.py`, through `crossing.Verdicts` |
| The specification folder holds nothing a worker may not see | `lanes.py` (`_spec_problems`) |
| The owner's lessons, and any a model drafts, hold no hidden-test detail | `engine/src/airlock_engine/lessons.py` (`hidden_detail`); `lanes.py` (`_lessons_problems`) |
| The build sandbox never holds the hidden tests; the test sandbox has no network | `images/src/airlock_sandbox/launcher.py`; `images/policies/validator.yaml` |
| The program under test is sealed | `harness/src/airlock_harness/sealed.py`; the launcher always passes `--seal` |
| Only the program's own processes reach the twins | `harness/src/airlock_harness/recorder.py` |
| A hidden checker is sealed as the program is, and what it prints is never read | `harness/src/airlock_harness/checkers.py` |
| The credential is read, or its command run, in one engine module, and goes to a provider, never a sandbox | `engine/src/airlock_engine/sandboxes.py`; `images/src/airlock_sandbox/session.py`; `images/providers/` |
| A worker's output and commits are checked for the credential | `images/src/airlock_sandbox/guard.py` |
| Host git never reads a worker's folder and takes in only a checked bundle | `engine/src/airlock_engine/gitio.py` (`SAFE`, `FROM_BUNDLE`, `fetch_bundle`) |
| A commit that changes CI workflows is not pushed | `stages/collect.py`, `gitio.changes_workflows` |
| Images come from the base branch and are named by content | `engine/src/airlock_engine/lane_images.py`; `images/src/airlock_sandbox/layers.py` |
| Package hosts are open for downloads only | `images/src/airlock_sandbox/policies.py` |
| A stopped worker's work is kept | `unfinished.py`, `stages/implement.py`, `stages/collect.py` |
| A ticket that gets no further is ended | `progress.py`, `runner.py` |
| A worker's spend is counted and stopped | `watchdog.py`, `prices.py`; at the gateway, `engine/src/airlock_engine/meter/` ([the spend meter](meter.md)) |
| What leaves the host about a run, other than its pull request, is a fixed list of fields | `engine/src/airlock_engine/view.py` (a notification's fields, and an export's); the receiver is run by `notify.py`; an export is read and written by `replay.py` |
| `airlock serve` answers only on this machine, only `GET`, never from a path it is given, and only with what `view.py` builds | `engine/src/airlock_engine/serve.py` (the `Host` check, the bind address, the run id looked up in the ledger, the credential scan) |
| The explainer's report stays on the host: `airlock report` prints it escaped, and only the live dashboard serves it, at its own address, as text | `engine/src/airlock_engine/view.py` (`HOST_ONLY`, `explanation`); `serve.py` (`_explanation`); `viewer/index.html` (`whyPanel`) |
| A skill is never installed where a worker or a reader would see it | `engine/src/airlock_engine/skills.py` (`project_problems`) |
| The replay page loads nothing and shows a worker's words only as text | `engine/src/airlock_engine/viewer/index.html` |
| A sandbox no live process owns is deleted | `images/src/airlock_sandbox/owners.py` |
| airlock names no project, language or toolchain where a project's rules are kept | `tools/check_generic.py`; `engine/src/airlock_engine/contract.py` |

What each of these rules is proven by is in [The clean room](clean-room.md).
