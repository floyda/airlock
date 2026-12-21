# airlock

[![CI](https://github.com/floyda/airlock/actions/workflows/ci.yml/badge.svg)](https://github.com/floyda/airlock/actions/workflows/ci.yml) [![MIT License](https://img.shields.io/badge/MIT-blue)](LICENSE)

A software factory on one Mac: a model codes each ticket in a sandbox, and tests it never sees decide whether the work passes.

airlock gives a ticket and its specification to a model in a sandbox, a small virtual machine with no route to the tests. Each commit is built in one sandbox and tested in another against hidden acceptance tests, and, if the lane asks, on the project's own CI; the model learns only what fails, and tries again. Work that passes becomes a pull request; work that does not is handed back to a person with what the model found unclear.

The hidden tests' expected results can be made by airlock too: two or more models read the specification apart, the host compares their answers, and what they agree on becomes hidden tests. Where they differ, the specification goes back to its owner.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/overview-dark.svg">
  <img alt="airlock in one picture: the host holds the hidden tests; a model writes code in one sandbox, the code is built in a second and tested in a third with no network; work that passes becomes a pull request, and work that does not is handed back to a person." src="docs/img/overview-light.svg" width="760">
</picture>

[How it all hangs together, in seven diagrams](docs/how-it-works.md)

## Highlights

From a worked example: two command-line programs, Rust and Python, built to one specification ([the code and its pull requests](https://github.com/floyda/airlock-lab#the-repositories)).

- **The specification did the work.** A one-line ticket passed all 185 hidden tests, on Sonnet 5.5 and Haiku 5.5 alike.
- **The cost is the hidden tests, not the model.** Both programs cost $0.93 of model work; the tests took a person and two models from 6 to 8 December, their cost unrecorded.
- **Nothing failed, so the repair loop went untested.** Every run on the real specification passed first time. A second worked example, on 13 December, went through a real repair round ([its write-up](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-13-second-worked-example.md)).
- **A model told only what fails can still say what is unclear.** Of six statements blurred on purpose, it settled four alone.
- **An unclear specification costs the wait for its owner, not the rework.** Once the specification was right, the fix took 28 seconds.
- **A smaller model was not cheaper.** Haiku 5.5 cost $0.42 to Sonnet 5.5's $0.28 on the same ticket (one run).

[The learnings in full, with evidence](docs/results.md#six-learnings)

## Results at a glance

Sonnet 5.5, 8 December 2026; costs at API prices.

| What was built                                                            | Result                                     | Time                 | Cost  |
|---------------------------------------------------------------------------|--------------------------------------------|----------------------|-------|
| The Python program                                                        | 185 of 185 hidden tests; merged            | 4 min 37 s           | $0.41 |
| The Rust program                                                          | 105 of 105; merged                         | 5 min 09 s           | $0.52 |
| The Python program, from a one-line ticket                                | 185 of 185                                 | 3 min 03 s           | $0.28 |
| From an ambiguous specification, after a failed first run changed airlock | 185 of 185, after the owner answered twice | about 26 min of work | $1.88 |

[All runs, and what is unproven](docs/results.md#the-runs)

## Documentation

| If you want to…        | Read                                                                                                                                       |
|------------------------|--------------------------------------------------------------------------------------------------------------------------------------------|
| Run it                 | [Getting started](docs/getting-started.md), [Operating airlock](docs/operating.md), [Rehearsing a release](docs/releasing.md)                     |
| Bring your own project | [Your project](docs/your-project.md)                                                                                                       |
| Judge its security     | [The clean room](docs/clean-room.md), [SECURITY.md](SECURITY.md)                                                                           |
| Change airlock         | [Architecture](docs/architecture.md), [Decisions](docs/decisions.md), [Interfaces](docs/interfaces.md), [CONTRIBUTING.md](CONTRIBUTING.md) |
| Weigh a trial at work  | [Trying it at work](docs/trying-it-at-work.md)                                                                                             |
| See the results        | [What stood out](docs/results.md)                                                                                                          |
| See how it works       | [How it works](docs/how-it-works.md): the whole factory, the zones, a ticket's path, the agreement lane, and what runs where              |
| Read the full record   | [The notebook](https://github.com/floyda/airlock-lab)                                                                                      |

## Status

- Needs macOS, OpenShell, Docker, git 2.44 or newer, Python 3.14 with uv, and a Claude subscription or API key; pull requests go to GitHub through `gh`, to GitLab through `glab` (tried on gitlab.com; a self-hosted instance has not been), or to a local bare repository.
- Nothing else has been tried; it is not packaged for installation.
- The worked example's scenario files are private for now: [why, and what is public](docs/results.md#the-scenario-files-are-private-for-now).

## Terms

Released under the MIT License; see [LICENSE](LICENSE).
