# airlock

A local software factory. A worker agent builds one ticket in a sandbox; a sealed validator tests the result against hidden tests the worker never sees.

- `harness/`: runs a project's hidden tests against a build and writes a scorecard.
- `images/`: the sandbox image, the worker and validator policies, and the launcher.
- `examples/toy/`: a toy project that exercises both.
- `docs/interfaces.md`: the file formats and command lines.

Run the tests with `uv run pytest`. Tests that need OpenShell: `uv run pytest -m sandbox`.
