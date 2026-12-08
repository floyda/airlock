# How airlock works, and why

airlock is a software factory that runs on one Mac. It takes a ticket, has a model build it in a sandbox, and tests the result against hidden tests the model never sees. Work that passes becomes a pull request for a person to review; work that does not is handed back to a person, with what the worker found unclear.

The model doing the building is called the **worker**. A **sandbox** is a small virtual machine with its own kernel, created for the work in hand and deleted after it. The **hidden tests** are a project's acceptance tests, kept on the host and run only in a sandbox the worker cannot reach. Each hidden test is a **scenario**, and each scenario checks one or more of the specification's acceptance criteria. When the work falls short, the worker is told which criteria are not met and how many scenarios fail, and tries again: that is the **repair loop**, and each pass through it is an **iteration**.

Four diagrams follow, each with the decision it shows and the reason for it. What building the worked example showed is in [What stood out](results.md).

## The zones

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

## One ticket's path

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

## What crosses to the worker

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

## The hand-back loop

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
