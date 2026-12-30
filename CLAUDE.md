# airlock, for an agent working on it

A software factory: a worker codes a ticket in a sandbox, and hidden tests it never sees decide whether the work passes. Map of the code: `docs/architecture.md`. Why it is so: `docs/decisions.md`. Formats and commands: `docs/interfaces.md`.

## Layout

- `engine/src/airlock_engine/`: the `airlock` command, the graph runner, the stages (`stages/`), the ledger, every word a worker is given (`crossing.py`).
- `images/src/airlock_sandbox/`: everything that touches OpenShell; policies in `images/policies/`.
- `harness/src/airlock_harness/`: runs hidden tests inside the test sandbox and writes a scorecard.
- `tools/`: `check_generic.py`, `check_docs.py` and their tests.

## Before your first commit in a clone

```
uv run pre-commit install
```

It runs a secret scan (gitleaks) and the two checks before each commit. Git does not copy hooks with a clone, so every new clone needs it, a cloud session's too. A git worktree uses its clone's hooks. Never commit with `--no-verify`: fix what the hook found.

## Before you say a change is done

```
uv run pytest                          # default suite; the engine part takes longest
uv run pytest -q harness images tools  # the quick part
uv run python tools/check_generic.py
uv run python tools/check_docs.py
uv run pre-commit run --all-files      # gitleaks on what is staged, and the two checks
```

The replay page's browser tests are marked `browser` and run only when asked: `uv run pytest -m browser` (they need a Chromium that Playwright downloaded, or `AIRLOCK_CHROMIUM` naming one, and fail without either).

airlock needs git 2.44 or newer. On an older git the tests that need git are skipped with that reason, so a run that skips the engine has not tested it: get a newer git rather than report "the same failures as main".

CI runs the checks and the default suite on every pull request, drafts included, and on every push to `main`; a branch with no pull request is not checked.

After changing `engine/src/airlock_engine/contract.py`: `uv run python -m airlock_engine.contract > docs/project-contract.md`.

## Cutting a release

One pull request bumps the version in the four `pyproject.toml` files, `uv.lock` and the engine's and harness's `__version__`, and adds the release's section at the top of `CHANGELOG.md`. The harness's hash then changes, so base images must be built again. Before it merges, the owner rehearses it on the toy, as [Rehearsing a release](docs/releasing.md) says, and its defects are fixed on its branch. Once it merges, the owner tags `main` (annotated, `airlock X.Y.Z: <topic>`) and makes a GitHub release named `airlock X.Y.Z` with the same words as the changelog. After updating airlock on a machine, run `airlock features` on each lane file there, choose with the owner what to turn on, and move the file's `reviewed` on.

A new optional setting in `lanes.py` needs a line in `SETTINGS` in `engine/src/airlock_engine/features.py`, with the release it will be in. The pull request that cuts a release adds how many it came with to `CAME_WITH` in `engine/tests/test_features.py`.

## Rules you must not break

- Never read the credential file (`~/.config/airlock/claude-token`, or the file a lane's `credential` names), and never print, log or commit a token.
- Never run tests marked `sandbox`, `meter`, `real` or `docker` unless asked: they start sandboxes, stop the installed meter, spend money, open pull requests or build Docker images. Never run `airlock run`, `airlock stubs`, `airlock judge`, `airlock images`, `airlock meter install` or `airlock-sandbox build-image` unasked either: they start sandboxes or build images.
- Never put a word of the worked example, or a product's name, in airlock: `check_generic` must stay clean. Say "the worked example".
- Never widen what crosses to a worker (`crossing.py`, `stages/filter.py`) without a design note the owner has agreed.
- Never make the host run, build or unpack what a worker wrote.
- A claim in the docs that something is proven names a test that exists.

Write in plain words, short sentences and British spelling, as the existing pages do. Test names are sentences.
