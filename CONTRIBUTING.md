# Contributing

For anyone changing airlock: how to run its tests and checks, and the few rules a change must keep.

Start with [Architecture](docs/architecture.md) for the map of the code and [Decisions](docs/decisions.md) for why it is as it is. airlock is a one-person research project; a pull request is welcome, and there is no promise of a review time.

## The tests

The repository is one `uv` workspace of three packages: `engine`, `images` (the sandbox package) and `harness`. Each has a `tests` folder; `tools` has the tests of the checks below.

```
uv run pytest                          # the default suite: every package, no sandbox, no money
uv run pytest -q harness images tools  # the quick part; the engine's own tests take longest
```

The default suite needs nothing but the checkout, `uv` and git 2.44 or newer. On an older git the tests that need git (marked `git`) are skipped with that reason, so such a run has not tested the engine. Five markers set apart the tests that need more, and the default run leaves them out:

| Marker | Needs | Run with |
|---|---|---|
| `sandbox` | macOS, a running OpenShell gateway, Docker, and the sandbox image built from this checkout (`uv run airlock-sandbox build-image`). Slow. With a credential file present, the escape test hands it to the gateway | `uv run pytest -m sandbox` |
| `meter` | The same, and the spend meter installed at the gateway (`uv run airlock meter install`). The tests stop the installed meter while they run and put it back; `engine/tests/test_meter_sandbox.py` says the whole file takes about twenty minutes. No model is called | `uv run pytest -m meter` |
| `real` | A credential, a `gh` login, and the GitHub repository the example lane names. It runs a real worker, spends money and opens a pull request | `uv run pytest -m real`, and only when that is meant |
| `docker` | Docker. Builds and runs small local images | `uv run pytest -m docker` |
| `browser` | Playwright's Chromium, or `AIRLOCK_CHROMIUM` naming a Chromium. Opens the replay page and the live dashboard in a real browser; without one they fail, saying where they looked | `uv run pytest -m browser` |

A test file name must be unique across the three packages (`tools/test_unique_test_names.py`). Test names are sentences that say what must hold.

## The checks

```
uv run python tools/check_generic.py   # airlock names no product it builds
uv run python tools/check_docs.py      # every link between pages, and every heading it names, is there
```

`pre-commit install` runs both before each commit, with gitleaks (in Docker) over what is staged; `pre-commit run --all-files` runs them by hand. CI runs the two checks, the default suite and gitleaks over the new commits on every pull request, drafts included, and on every push to `main`, on Linux. A branch with no pull request is neither tested nor scanned for secrets. CI is given no secret and never runs the `sandbox`, `meter` or `real` tests. In a git worktree the gitleaks hook fails, as its `.git` is outside the folder Docker is given: run it from a clone.

`check_generic` fails on any word of the worked example, in a file or in a file name. The files that hold a project's rules (`engine/src/airlock_engine/contract.py`, the templates, the prompts and `docs/project-contract.md`) must also name no language, package manager or toolchain. `check_docs` reads only files git knows about, so add a new page before checking it.

`docs/project-contract.md` is generated from `contract.py` and a test holds the two together. After changing the contract:

```
uv run python -m airlock_engine.contract > docs/project-contract.md
```

## Rules a change must keep

- **What crosses to a worker changes only with a design note.** `engine/src/airlock_engine/crossing.py` builds every word a worker is given, and its opening comment is the list. A change that adds to that list, or to what the filter keeps from a scorecard, is a change to the clean room: say in the pull request what would cross, why, and what it gives away about the hidden tests. Then change the list, `docs/interfaces.md` ("What may cross to a worker") and `engine/tests/test_crossing.py` together.
- **The host never runs, builds or unpacks what a worker wrote.** Git on the host runs only in the host's own repositories, with the settings in `engine/src/airlock_engine/gitio.py`.
- **No credential in a sandbox, a log, the ledger or a prompt.** In the engine, only `engine/src/airlock_engine/sandboxes.py` reads the credential file.
- **A claim in the docs names its test.** Where [The clean room](docs/clean-room.md) or [Interfaces](docs/interfaces.md) says something holds, it names a test that exists.

A way past the clean room is a security report, not a pull request: see [SECURITY.md](SECURITY.md).
