# airlock

airlock is a software factory that runs on one Mac. It takes a ticket, has a model build it in a sandbox, and tests the result against hidden tests the model never sees. Work that passes becomes a pull request for a person to review; work that does not is handed back to a person, with what the worker found unclear.

The model doing the building is called the **worker**. A **sandbox** is a small virtual machine with its own kernel, created for the work in hand and deleted after it. The **hidden tests** are a project's acceptance tests, kept on the host and run only in a sandbox the worker cannot reach. Each hidden test is a **scenario**, and each scenario checks one or more of the specification's acceptance criteria. When the work falls short, the worker is told which criteria are not met and how many scenarios fail, and tries again: that is the **repair loop**, and each pass through it is an **iteration**.

## The question

Can a worker in a sandbox build real software against tests it never sees? What does it cost? And what does a person still have to do?

airlock was tried on a worked example: two command-line programs, one in Rust and one in Python, built to one written specification. The first signs and the second checks what it signed. Every run, figure and review is in [the project's notebook](https://github.com/floyda/airlock-lab).

## What stood out

- **The specification did the work.** A ticket whose whole body was one line passed all 185 hidden scenarios, on Sonnet 5.5 and on Haiku 5.5 alike. Neither the wording nor the model changed whether the code was right; the ticket changed only what tests cannot see, such as a linter, a type checker and the worker's own 65 tests. [The tickets](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-tickets)
- **The cost is the hidden tests, not the model.** The model work for both programs cost $0.93. The hidden tests took from 6 to 8 December to write. [What to settle first](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#for-production-use-what-to-settle-first)
- **Nothing failed, so the repair loop went untested.** Every run on the real specification passed at its first iteration. The loop was only exercised once a copy of the specification was made ambiguous on purpose, with six exact statements blurred. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A worker told only which criteria fail, and by how many scenarios, can still say what is unclear.** Of the six blurred statements it settled four alone. Both times it was handed back to a person, its account of what was unclear named the real gap. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **An unclear specification costs the wait for its owner, not the rework.** Once the specification was right, the fix took 28 seconds. The run took 217 minutes from start to end, for about 26 minutes of work. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A smaller model was not cheaper.** On the same one-line ticket, Haiku 5.5 took 40 model turns to Sonnet 5.5's 11, and cost $0.42 against $0.28. It is one run. [The runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

The runs behind them, all on 8 December, on Sonnet 5.5 unless named. Costs are Claude Code's own figure at API prices. [The full table](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

| What was built | Result | Iterations | Time | Cost |
|---|---|---|---|---|
| The Python program, from a full ticket | 185 of 185 hidden scenarios; merged | 1 | 4 min 37 s | $0.41 |
| The Rust program, from a full ticket | 105 of 105; merged | 1 | 5 min 09 s | $0.52 |
| Both together, with no model: what one signs, the other checks | 206 of 206 | 1 | 5 min 17 s | $0.00 |
| The Python program, from a one-line ticket | 185 of 185 | 1 | 3 min 03 s | $0.28 |
| The same, on Haiku 5.5 | 185 of 185 | 1 | 7 min 44 s | $0.42 |
| The Python program, from the ambiguous specification, after airlock was changed | 185 of 185, after the owner answered twice | 12 | about 26 min of work | $1.88 |

## How it is built, and why

### The zones

```mermaid
flowchart TD
    worker["Worker sandbox<br/>its branch and the specification"]
    build["Build sandbox"]
    subgraph host["The host: your Mac"]
        engine["Engine"]
        tests[("Hidden tests")]
    end
    test["Test sandbox<br/>no network"]
    gateway["OpenShell gateway<br/>holds the model token"]
    model["Model API"]
    packages["Package hosts"]
    github["GitHub"]

    engine -->|"its branch, the specification, the prompt"| worker
    worker -->|"its commits, as one file"| engine
    engine -->|"the commit"| build
    build -->|"built archive, never opened on the host"| engine
    engine -->|"the archive"| test
    tests -->|"copied in"| test
    test -->|"scorecard"| engine
    worker -->|"model calls, downloads"| gateway
    build -->|"downloads"| gateway
    gateway -->|"token added"| model
    gateway -->|"GET and HEAD only"| packages
    engine -->|"push, pull request"| github
```

The worker never holds the hidden tests, the tests never see the network, and the host never runs what a worker wrote. Code is built in one sandbox and tested in another, so the worker's build never runs beside the tests. The model token stays at the gateway, which adds it to each call on the way out; the worker holds a placeholder. Only the host pushes to GitHub.

### One ticket's path

```mermaid
flowchart TD
    intake["intake<br/>every criterion has hidden tests"] --> prepare["prepare<br/>a clean clone and a branch"]
    prepare --> implement
    subgraph loop["The repair loop"]
        implement["implement<br/>the worker writes and commits"] --> collect["collect<br/>take the commit out"]
        collect -->|"new commit"| validate["validate<br/>build, then run the hidden tests"]
        validate -->|"scored"| filter["filter<br/>each criterion met or not"]
        collect -->|"no commit"| implement
        validate -->|"build failed"| implement
        filter -->|"not passed"| implement
    end
    filter -->|"passed"| deliver["deliver<br/>a pull request"]
    loop -->|"iterations used, or no commit twice running"| handback["hand back<br/>a draft pull request"]
    intake -->|"refused"| stop(["The run stops for a person"])
    filter -->|"untestable"| stop
```

A ticket names its **gate**: the acceptance criteria that must be met for it to pass. Its path is a fixed graph, declared in a file, not an agent deciding what to do next. A run that does not pass is **handed back**: if it collected any commit, the branch is pushed and opened as a draft pull request marked `[not passing]`. A run stopped by its cost limit is handed back the same way; tests show this, no real run has yet. airlock never merges.

### What crosses to the worker

```mermaid
flowchart TD
    subgraph host["On the host"]
        words["The ticket and<br/>the owner's feedback"]
        brief["Project brief<br/>build command, folders, hosts,<br/>the tests' entry points"]
        fixed["Fixed sentences<br/>no new commit; commit refused"]
        log["Build log"]
        card["Scorecard"]
        filter["filter"]
        kept["Kept back<br/>each scenario's id, input and output"]
        crossing["crossing.py"]
    end
    worker["Worker"]

    words -->|"as written"| crossing
    brief --> crossing
    fixed --> crossing
    log -->|"its end, as plain text"| crossing
    card --> filter
    filter -->|"met or not met, and counts"| crossing
    card -.->|"never crosses"| kept
    crossing -->|"the prompt"| worker
```

One module, `crossing.py`, builds every word a worker is given: what can reach a worker is one list. From the hidden tests, a worker learns the names of the programs they call, each criterion's id, whether it is met, and how many of its scenarios fail. No scenario's name, input or expected output crosses. The specification is copied into the worker's sandbox beside the branch.

### The hand-back loop

```mermaid
flowchart TD
    run["A run of the repair loop"] -->|"passes"| ready["Pull request, ready"]
    run -->|"stuck, out of iterations or over its cost limit"| draft["Draft pull request, not passing<br/>the counts, their trend, what was unclear"]
    draft -->|"why a person is needed"| owner(["The specification's owner"])
    ready -->|"review"| owner
    owner -->|"answers in it"| spec["The specification"]
    owner -->|"airlock feedback"| round["A new round of the same run<br/>same branch, same pull request"]
    spec -->|"read by the next worker"| round
    round --> run
    owner -->|"merges"| merged(["Merged"])
```

A person is told what the worker found unclear and how the count of failing scenarios moved. The owner answers in the specification and gives the run feedback that points at the change. The same run carries on in a new **round**: the repair loop again, on the same branch and pull request. After a cost stop, feedback is taken only once the limit is raised.

## What is not proven

- **The repair loop on the real specification.** Every such run passed first time; the loop is proven on the ambiguous copy only.
- **Feedback on a run that had passed**, such as a review comment, on real GitHub. Tests cover it; no real run has.
- **More than one ticket in flight.** Two pull requests in review at once from separate queues, or a ticket waiting behind a handed-back draft.
- **That a smaller model is never cheaper.** One run says it was not; it is one run.

The full list, and what to settle before production use: [Not proven](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#not-proven).

## The hidden tests are private for now

No test is public: the tests themselves, their inputs and their expected results stay private while the worked example is in use, and will be published, frozen and dated, when it is retired. A run against tests a worker could find proves nothing. Meanwhile the method can be checked: every expected result is derived twice, by two readers who cannot see each other's answer ([the hidden tests' design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-05-piece5a-holdouts-design.md)), and the notebook records 280 cases agreed that way and the first two test folders shown to fail on six deliberately trivial builds ([the roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md)). The runs above were made before the example's code was public; a later run, by a worker that can search the web, could find the finished code and would not be a clean test.

## Where to go next

- To run it on your machine: [Getting started](docs/getting-started.md), then [Operating airlock](docs/operating.md).
- To bring your own project: [Your project](docs/your-project.md), with [the project contract](docs/project-contract.md) as reference.
- To judge whether a worker can cheat or get out: [The clean room](docs/clean-room.md), and [SECURITY.md](SECURITY.md) to report a problem.
- To change airlock: [Architecture](docs/architecture.md), [Decisions](docs/decisions.md), [Interfaces](docs/interfaces.md) and [CONTRIBUTING.md](CONTRIBUTING.md).
- To weigh a trial at work: [Trying it at work](docs/trying-it-at-work.md).
- The full record: [the notebook's roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md).

## Status and terms

airlock runs on macOS with OpenShell (its MicroVM sandboxes) and Docker, Python 3.14 with uv, and a Claude subscription. Pull requests go to GitHub through the GitHub command-line tool, or to a local bare repository. Nothing else has been tried, and it is not packaged for installation.

Released under the MIT License; see [LICENSE](LICENSE).
