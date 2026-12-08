# How airlock works, and why

airlock is a software factory that runs on one Mac. It takes a ticket, has a model build it in a sandbox, and tests the result against hidden tests the model never sees. Work that passes becomes a pull request for a person to review; work that does not is handed back to a person, with what the worker found unclear.

The model doing the building is called the **worker**. A **sandbox** is a small virtual machine with its own kernel, created for the work in hand and deleted after it. The **hidden tests** are a project's acceptance tests, kept on the host and run only in a sandbox the worker cannot reach. Each hidden test is a **scenario**, and each scenario checks one or more of the specification's acceptance criteria. When the work falls short, the worker is told which criteria are not met and how many scenarios fail, and tries again: that is the **repair loop**, and each pass through it is an **iteration**.

Four diagrams follow, each with the decision it shows and the reason for it. What building the worked example showed is in [What stood out](results.md).

## The zones

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/zones-dark.svg">
  <img alt="The zones: the host alone holds the hidden tests and pushes to GitHub; the worker, build and test sandboxes each receive only what is drawn; the test sandbox has no network; the worker and the build reach the outside only through the OpenShell gateway, which holds the model token." src="img/zones-light.svg" width="760">
</picture>

The worker never holds the hidden tests, the tests never see the network, and the host never runs what a worker wrote. Code is built in one sandbox and tested in another, so the worker's build never runs beside the tests. The model token stays at the gateway, which adds it to each call on the way out; the worker holds a placeholder. Only the host pushes to GitHub.

## One ticket's path

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/ticket-path-dark.svg">
  <img alt="One ticket's path: intake and prepare, then a repair loop of implement, collect, validate and filter that goes round again on no commit, a failed build or a gate not passed; a pass is delivered as a pull request, a loop that runs out or is stuck is handed back as a draft, and a refused ticket or an untestable gate stops the run for a person." src="img/ticket-path-light.svg" width="760">
</picture>

A ticket names its **gate**: the acceptance criteria that must be met for it to pass. Its path is a fixed graph, declared in a file, not an agent deciding what to do next. A run that does not pass is **handed back**: if it collected any commit, the branch is pushed and opened as a draft pull request marked `[not passing]`. A run stopped by its cost limit is handed back the same way; tests show this, no real run has yet. airlock never merges.

## What crosses to the worker

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/crossing-dark.svg">
  <img alt="What crosses to the worker: every word passes through one module, crossing.py, which takes the ticket and feedback as written, the project brief, fixed sentences, the end of the build log and only met or not met with counts from the scorecard; each scenario's id, input and output is kept back." src="img/crossing-light.svg" width="760">
</picture>

One module, `crossing.py`, builds every word a worker is given: what can reach a worker is one list. From the hidden tests, a worker learns the names of the programs they call, each criterion's id, whether it is met, and how many of its scenarios fail. No scenario's name, input or expected output crosses. The specification is copied into the worker's sandbox beside the branch.

## The hand-back loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="img/hand-back-dark.svg">
  <img alt="The hand-back loop: a run that passes opens a ready pull request; one that is stuck, out of iterations or over its cost limit opens a draft saying why a person is needed; the owner answers in the specification and gives feedback, and the same run carries on in a new round on the same branch and pull request until the owner merges." src="img/hand-back-light.svg" width="760">
</picture>

A person is told what the worker found unclear and how the count of failing scenarios moved. The owner answers in the specification and gives the run feedback that points at the change. The same run carries on in a new **round**: the repair loop again, on the same branch and pull request. After a cost stop, feedback is taken only once the limit is raised.
