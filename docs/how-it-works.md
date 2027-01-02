# How airlock works, and why

airlock is a software factory that runs on one Mac. It takes a ticket, has a model build it in a sandbox, and tests the result against hidden tests the model never sees. Work that passes becomes a pull request for a person to review; work that does not is handed back to a person, with what the worker found unclear. Before that, airlock can also work out the hidden tests' expected results, by having two or more models read the specification apart and agree.

The model doing the building is called the **worker**. A **sandbox** is a small virtual machine with its own kernel, created for the work in hand and deleted after it. The **hidden tests** are a project's acceptance tests, kept on the host and run only in a sandbox the worker cannot reach. Each hidden test is a **scenario**, and each scenario checks one or more of the specification's acceptance criteria. When the work falls short, the worker is told which criteria are not met and how many scenarios fail, and tries again: that is the **repair loop**, and each pass through it is an **iteration**.

A **lane** is one project's settings in the lane file: its repository, specification, hidden tests, credential, budgets and the path its runs take. A **ticket lane** builds tickets. An **agreement lane** builds no code: it gives **cases** (inputs only, in **chunks**) to **readers**, models that each work out the expected answers alone, and compares what they say. Either kind of run that cannot go on is **handed back** to a person, who answers in the specification; the run then carries on in a new **round**.

A few more words name the checks added since. A ticket is judged on its own criteria and on those earlier tickets **carried** forward, so the hidden tests are a regression suite. **Stubs** are trivial programs, such as one that prints nothing, that every hidden test must fail before a ticket is judged on it. A **judge run** builds and tests the base branch with the hidden tests and no worker. A **saboteur** is a worker asked to break one criterion of a passed attempt, to see whether the hidden tests catch it. **Lessons** are the owner's short advice on how to work on the project, given to every ticket worker of a lane; a model may suggest more, and only the owner adopts one. Two kinds of thing are called a **checker**: a hidden checker is the project's own program that judges an output, inside the test sandbox; an agreement lane's checker is a model that reads a spec edit and lists the cases it could change (`recheck`).

Seven diagrams follow, each with the decision it shows and the reason for it. What building the worked example showed is in [What stood out](results.md).

## From a specification to merged code

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/factory-dark.svg">
  <img alt="From a specification to merged code: the owner writes a specification and cases; an agreement lane has two or more readers answer each chunk of cases apart, compares their answers on the host and writes the agreed ones into the hidden tests by a template; a ticket lane then has a worker code each ticket, built and tested against those hidden tests and, under gate, the project's own CI, until a pull request opens for a person to merge. Whatever does not agree or pass is handed back to the owner, who answers in the specification." src="img/factory-light.svg" width="760">
</picture>

The whole factory is two kinds of lane around one specification. The owner writes the specification and the cases. An agreement lane turns the cases into hidden tests: readers answer them apart, the host compares, and the `scenarios` stage writes what they agreed into the hidden-tests folder by a template, with no model. A ticket lane then builds the product against those tests, one ticket at a time. Every way the work can stop leads to the owner, and every answer the owner gives goes into the specification, where every later reader and worker reads it.

Some steps stay with people: writing the cases and the scenarios template, proving hand-written hidden tests (`airlock stubs`, and `airlock-harness mutants` once a passing build exists; the `scenarios` stage tries what it writes against the stubs itself, and a ticket lane will not start on hidden tests no stubs run has passed: [Your project](your-project.md#how-they-are-proved)), judging the criteria a person judges, and merging. airlock never merges.

## The zones

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/zones-dark.svg">
  <img alt="The zones: the host alone holds the hidden tests and pushes to GitHub or GitLab; the worker, build and test sandboxes each receive only what is drawn; the test sandbox has no network; the worker and the build reach the outside only through the OpenShell gateway, which holds the model token." src="img/zones-light.svg" width="760">
</picture>

The worker never holds the hidden tests, the tests never see the network, and the host never runs what a worker wrote. Code is built in one sandbox and tested in another, so the worker's build never runs beside the tests. The model token stays at the gateway, which adds it to each call on the way out; the worker holds a placeholder. Only the host pushes, to GitHub or GitLab.

An agreement lane adds more kinds of sandbox, not drawn here. The two that matter most are a reader's, which holds the specification, one chunk's case inputs and the answer format, and an explainer's, for a round that did not agree; with `writer` set, another holds the model that writes case inputs, and it never sees an answer. None of them holds a repository, and none meets a worker's sandbox. Every zone, and what it can reach, is in [The clean room](clean-room.md#the-zones).

## One ticket's path

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/ticket-path-dark.svg">
  <img alt="One ticket's path: intake, prepare, then the repair loop of implement, collect, validate and filter, which goes round again on no commit, a failed build or a gate not passed; under pipelines: gate, an attempt that meets every criterion is tried on the project's own CI, and a red pipeline goes round again too; with quality.review set, a reviewer then reads the passed attempt, and what it finds of a high or medium risk goes round again; with sabotage set, saboteurs then try to break the passed attempt and report what the hidden tests caught; a pass is delivered as a pull request, a loop that runs out or is stuck is handed back as a draft, and a refused ticket, an untestable gate, or an attempt that failed only hidden tests recheck carried stops the run for a person." src="img/ticket-path-light.svg" width="760">
</picture>

A ticket names its **gate**: the acceptance criteria it adds. To pass, a run must meet those and every criterion earlier passed tickets delivered. Its path is a fixed graph, declared in a file, not an agent deciding what to do next. On a GitHub or GitLab lane, unless the owner says otherwise (`pipelines`), an attempt that meets every criterion is also tried on the project's own CI (a GitLab pipeline, or the GitHub Actions runs its push started), and a red one sends the worker round again with each failed job's name and log tail. Otherwise, a pass goes straight to `deliver`, and its report says so. With `sabotage` set, saboteurs first try to break a few of the gate's criteria in copies of the passed attempt; what they find is reported and never stops the ticket. When every hidden test an attempt failed was written from an answer `recheck` carried without reading it again, the run stops for the owner instead of sending the worker round. A run that does not pass is **handed back**: if it collected any commit, the branch is pushed and opened as a draft pull request marked `[not passing]`, or `[findings open]` when it met every criterion and what the reviewer found was not put right. A run stopped by its cost limit is handed back the same way; tests show this, no real run has yet. airlock never merges.

Hidden tests cannot see whether the code can be read and changed, so a lane may also set `quality`. A file that the ticket made longer than the lane allows sends a passed attempt round again. A **reviewer**, a model in a fresh sandbox, reads each passed attempt and writes at most five findings, each with its risk. Those of a high or medium risk go back to the worker, which puts them right or says why not; the rest are for the owner, in the pull request. At every fifth ticket it reads the whole project too, for what grew a little at a time ([Quality, for what tests cannot see](interfaces.md#quality-for-what-tests-cannot-see)).

## What crosses to the worker

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/crossing-dark.svg">
  <img alt="What crosses to the worker: every word passes through one module, crossing.py, which takes the ticket and feedback as written, the project brief, fixed sentences, the end of the build log and of each failed CI job's log, and only met or not met with counts from the scorecard; each scenario's id, input and output is kept back." src="img/crossing-light.svg" width="760">
</picture>

One module, `crossing.py`, builds every word a worker is given: what can reach a worker is one list. From the hidden tests, a worker learns the names of the programs they call, each criterion's id, whether it is met, and how many of its scenarios fail. No scenario's name, input or expected output crosses. The specification is copied into the worker's sandbox beside the branch. A CI job's log may cross because the hidden tests never leave the host, so nothing of them can be in it.

## The hand-back loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/hand-back-dark.svg">
  <img alt="The hand-back loop: a run that passes opens a ready pull request; one that is stuck, out of iterations or over its cost limit opens a draft saying why a person is needed; the owner answers in the specification and gives feedback, and the same run carries on in a new round on the same branch and pull request until the owner merges." src="img/hand-back-light.svg" width="760">
</picture>

A person is told what the worker found unclear and how the count of failing scenarios moved. The owner answers in the specification and gives the run feedback that points at the change. The same run carries on in a new **round**: the repair loop again, on the same branch and pull request. A ticket stopped by its cost limit keeps its work: it is tested and handed back as a draft, and `airlock resume RUN --usd N` carries it on from there. A ticket that gets no further in three attempts is handed back too ([When a ticket reaches a limit](interfaces.md#when-a-ticket-reaches-a-limit)).

## An agreement lane's round

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/agreement-dark.svg">
  <img alt="An agreement lane's round: with recheck set, a checker first lists the cases a spec edit could change, and only those are read; the readers work side by side, and each gets the specification, the chunk's case inputs and the answer format in a fresh sandbox of its own; the host compares their answers by one rule; with relook set, a few split cases are read once more by fresh readers; if every case agrees, the scenarios stage writes them into the hidden tests by a template and tries them on stubs, and unless judge is off each ticket lane's base branch is then judged with them; if not, an optional explainer describes the disagreement without picking an answer, the run is handed back, and once the owner has fixed the specification, airlock feedback commits the fix with a note and starts a new round of fresh readers." src="img/agreement-light.svg" width="760">
</picture>

A test is only as good as its expected result. So each expected result is worked out at least twice, from the specification alone, by readers who cannot see each other's answers. The host compares them by one rule for every project: equal as JSON values. Where readers differ, either one misread, or the specification reads two ways; only the owner can say which, so the run is handed back with a report of each case. With `explain` set, one more model first writes the owner a short account of why they differed, setting the readings side by side; it never says which is right, because choosing is the owner's. The owner answers by editing the specification; `airlock feedback` commits that edit with a short note in `CLARIFICATIONS.md`, so the next round's readers, and every later worker, read the same words. Any edit leaves every other chunk's answers from another spec; with `recheck` set, one more model reads the change beside a chunk's case inputs, never its answers, and lists the cases the change could alter, and only those are read again. Once there are many older tests, the product is asked first: it plays them in a sandbox, and only those that run a function the edit is marked as touching go to that model ([the map of marks](interfaces.md#the-map-of-marks)). With `scenarios` set, an agreed chunk's answers become scenarios by a template the owner writes once: the one place airlock writes into the hidden tests. They are tried against the stubs at once, and the base branch of each ticket lane that uses them is then judged with them, so the owner learns what a spec change broke. With `relook` set, a round that splits on a few cases has fresh readers read only those before the chunk is handed back. A run with no chunk named takes every chunk not yet agreed on the spec as it is now, as one **pool**, so each reader reads the specification once for all of them. The formats are in [An agreement lane](interfaces.md#an-agreement-lane).

## What runs where

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/where-it-runs-dark.svg">
  <img alt="What runs where: on the Mac, the airlock engine writes the ledger, which airlock serve only reads for a browser on the same machine; the engine builds images with Docker, hands a run's fixed fields to the owner's notify program, and reaches GitHub or GitLab only through gh or glab; OpenShell's gateway starts every sandbox and holds the model token, asks the optional spend meter about each call, and is the only way out for the worker (or saboteur, or reviewer), reader (or checker), explainer and build sandboxes; the test sandbox has no network." src="img/where-it-runs-light.svg" width="760">
</picture>

Everything runs on one Mac. The engine is the `airlock` command: `run`, `resume` and `feedback` drive a run and append to the **ledger**, one SQLite file beside the lane file that is only ever added to; `explain`, `judge`, `stubs` and `judged` add runs or stages of their own. Everything else reads it. Each row is linked to the one before by a hash, so a row changed or removed later shows wherever the ledger is read, and stops new runs; a ledger rewritten whole shows only against a hash kept elsewhere, such as in a notification ([The chain](interfaces.md#the-chain)). `airlock serve` is the live dashboard, on `127.0.0.1` only; `status`, `report`, `watch` and `export` read it too. The forge is reached only through `gh` or `glab`, logged in as you; no forge credential enters a sandbox. The OpenShell gateway starts each sandbox, adds the model token to each call on the way out, and, with the [spend meter](meter.md) installed, asks it first whether the call may go.

Besides the pull request, three things show a run outside the terminal, and all three take their fields from one module, `view.py`, as a worker's words come from `crossing.py`: a [notification](operating.md#notifications) to a program you name (ids, counts and codes only), an [export](operating.md#replays) of one run to a file or a replay page, and the [live dashboard](operating.md#watching-a-run-in-the-browser). None ever holds a scenario or a build log. The explainer's report is shown by the dashboard alone, which answers only on this machine.
