# airlock

A local software factory. A worker agent builds one ticket in a sandbox; a sealed validator tests the result against hidden tests the worker never sees.

- `harness/`: runs a project's hidden tests against a build and writes a scorecard.
- `images/`: the sandbox image, the worker and validator policies, and the launcher.
- `engine/`: takes a ticket through a worker, validation and repair to a pull request; the `airlock` command.
- `examples/toy/`: a toy project that exercises all three; its lane file is `examples/toy/lanes.yaml`.
- `docs/interfaces.md`: the file formats and command lines.

Run the tests with `uv run pytest`. Tests that need OpenShell: `uv run pytest -m sandbox`. Tests that spend money or touch GitHub: `uv run pytest -m real`, only when you mean to.

Build the sandbox image before the sandbox tests or a run, and again whenever the harness changes: `uv run airlock-sandbox build-image`. `uv run airlock check` notes when the image is older than the harness in the checkout. To use an image under another name, set `AIRLOCK_IMAGE`.
