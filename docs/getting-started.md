# Getting started

For someone with a Mac who wants to run airlock: after this page you will have run the toy ticket from nothing to a pull request, and know what it cost and what to do when it stops.

The words used here (worker, sandbox, hidden tests, gate, repair loop, iteration, handed back) are explained in [How airlock works, and why](how-it-works.md).

## What is needed

| Thing | What airlock expects |
|---|---|
| macOS | Nothing else has been tried. |
| OpenShell | 0.1.11 with the MicroVM driver, its gateway running. What airlock relies on is in [OpenShell notes](openshell-notes.md). |
| Docker | To build the sandbox image. OpenShell starts sandboxes from the local image by name. |
| `uv` | Runs airlock, which needs Python 3.14 or later. |
| A Claude subscription token | A file holding the token alone, at `~/.config/airlock/claude-token`. It goes to an OpenShell provider, never into a sandbox. A Console API key works too, at `~/.config/airlock/api-key` (the `toy-key` lane). |
| `gh`, logged in to GitHub | The host pushes and opens pull requests through it; no GitHub credential enters a sandbox. |
| A GitHub repository of your own | For the toy to build into (below). |

airlock is not packaged. It runs from a clone of this repository, and every command below is run from the clone's top folder.

The token file holds a Claude Code OAuth token, the kind `claude setup-token` prints. Keep it readable by you alone, and outside any folder a lane hands to a worker; `airlock check` refuses a lane whose specification folder holds it.

Check that the gateway answers:

```
$ openshell status
Server Status

  Gateway: openshell
  Server: https://localhost:17670
  Status: Connected
  Authentication: Authenticated (mTLS transport)
  Version: 0.1.11
```

And that `gh` is logged in (trimmed):

```
$ gh auth status
github.com
  ✓ Logged in to github.com account <you> (keyring)
  - Git operations protocol: https
```

## Build the sandbox image

Every sandbox starts from one local image, `airlock-base:dev`, holding Claude Code and the harness that runs the hidden tests. Build it once, and again when `airlock check` says the harness changed. Not run for this page (it builds an image):

```
uv run airlock-sandbox build-image
```

## Point the toy lane at your repository

A **lane** is one project's settings on the host: its repository, the specification folder handed to the worker, the hidden tests, the build command, the tickets, the credential, the budgets and the graph of stages. The toy's lanes are in `examples/toy/lanes.yaml`, beside its specification (`spec/`), hidden tests (`holdouts/`) and one ticket (`tickets/T-001.md`, "Write convert").

Both toy lanes name the toy repository. Change them to a repository of your own, and the commit identity to yours. Delete the lane you have no credential for: `check` and `run` refuse a lane file in which any lane's credential file is missing.

```yaml
repo:       {forge: github, name: <owner>/<repo>, base: main}
commit:     {name: airlock worker, email: <your no-reply address>}
```

airlock needs only a repository it can clone with the `base` branch, `main` here, holding at least one commit. The toy runs were made on a repository that also held, on `main`:

- a `README.md` giving the build rules the ticket points to: Python 3, standard library only, nothing downloaded; `sh build.sh` works from a clean checkout and leaves `out/bin/convert` executable;
- `build.sh`, copied from `examples/toy/product/build.sh`;
- a copy of the specification under `spec/`, from `examples/toy/spec/`. The worker is given the specification separately; the ticket's wording names this copy.

Keep GitHub Actions off for it: workflows already on the base branch run the worker's scripts when its branch is pushed, and `airlock check` says so when Actions is on.

A local bare repository works in place of GitHub: `repo: {forge: local, name: <path to bare.git>, base: main}`. Its pull requests are entries in `airlock-pull-requests.json` inside it ([interfaces](interfaces.md#the-engine)).

## Check the lane

`airlock check` reads the lane file, its graphs and its tickets, asks Docker about the image and GitHub about the repository, and starts nothing:

```
$ uv run airlock check --lanes examples/toy/lanes.yaml
examples/toy/lanes.yaml: nothing wrong
note: lane toy: the engine's own count; a second Claude Code in the sandbox is not counted, and request bodies are not checked; past ticket_usd a ticket can go over by the calls in flight when the watchdog trips, up to about $1.12 each for claude-sonnet-5-5
note: lane toy: web search is on; a worker can put what it can read (the repo and the spec, never the hidden tests or the credential) into search queries; set web_search: false to stop it
...
```

A problem is one line on standard error, with exit status 2, and `run` starts nothing until it is fixed. A note never stops anything; the first is explained in [Operating airlock](operating.md#budgets-and-the-meter).

`airlock list` shows the ticket waiting:

```
$ uv run airlock list --lanes examples/toy/lanes.yaml
toy
  T-001  Write convert  none
toy-key
  T-001  Write convert  none
```

## Run the toy ticket

Not run for this page (it calls a model and opens a pull request):

```
uv run airlock run --lanes examples/toy/lanes.yaml --lane toy
```

It runs the first ticket with no run yet, printing a line per event: a time and two spaces for the engine's lines, a time and `>` for the worker's. The run is named after the ticket and a counter, `T-001-1`, and its branch is `ticket/T-001-1`. It ends with one line: `T-001-1: passed`, `T-001-1: failed: REASON` or `T-001-1: stopped: REASON`. Exit status 0 means passed, 1 failed, 2 stopped for a person or could not start.

A pass opens a pull request on your repository, with the ticket, a table of the gate's criteria, the iterations, time and cost, and the worker's own summary. airlock never merges: review it and merge it yourself. [Your project](your-project.md#reviewing-a-pull-request) says what to look for.

Run files go in `examples/toy/.airlock/`, which holds a `.gitignore` of its own so nothing there is committed.

## What it costs

On 5 December 2026 the toy ticket passed at its first iteration on both lanes: on the subscription in 1 min 27 s, at $0.09 by Claude Code's own figure at API prices, which a subscription does not bill per run; on an API key in 1 min 16 s, for $0.07 of real spend ([the runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-05-piece3-engine-proof.md#the-real-runs)). Each toy lane allows a ticket $2.00 (`ticket_usd`) and four iterations.

To see a run's time, tokens and cost stage by stage (not run for this page; there is no run in this checkout):

```
uv run airlock report --lanes examples/toy/lanes.yaml T-001-1
```

## When the first run stops

`airlock status` says where a run is, and for a stopped run, what it needs and the command to carry on:

```
uv run airlock status --lanes examples/toy/lanes.yaml
```

Before any run it prints `there are no runs yet` and exits 2. Once a run has stopped, the last line reads `needs a person: REASON. Then: airlock resume T-001-1`.

| What you see | What to do |
|---|---|
| `check` says the sandbox image is not built, or holds an older harness | `uv run airlock-sandbox build-image`, then `check` again |
| `check` says `credential file not found` | Put the credential at the path the lane names, or delete that lane |
| `stopped: login_rejected` | The model's token, or GitHub's login, was refused; the detail says which. Replace the token file's contents, or log in again with `gh`, then `airlock resume RUN` |
| `stopped: forge_unreachable` | GitHub could not be reached after three retries; check `gh auth status`, then resume |
| `stopped: usage_limit` | The subscription's usage limit was reached; resume once it resets |
| `run` says `no ticket is waiting` | T-001 has run already. Name it to run it again: `... --lane toy T-001` |
| `failed: attempts_exhausted` | Four iterations did not pass. The toy lanes have no hand-back stage, so no pull request is opened; `airlock report RUN` shows what each iteration did |
| Ctrl-C, or a closed terminal | The sandboxes are closed on the way out. `airlock resume RUN` carries on |

Every stop and its fixed response is in [Operating airlock](operating.md#when-a-run-stops).

## Next

- [Operating airlock](operating.md): the lane file, each command, budgets and the meter, reading a pull request.
- [Your project](your-project.md): what a project of your own must supply.
