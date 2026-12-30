# Getting started

For someone with a Mac who wants to run airlock: after this page you will have run the toy ticket from nothing to a pull request, and know what it cost and what to do when it stops.

The words used here (worker, sandbox, hidden tests, gate, repair loop, iteration, handed back) are explained in [How airlock works, and why](how-it-works.md).

## What is needed

| Thing | What airlock expects |
|---|---|
| macOS | Nothing else has been tried. |
| OpenShell | The sandbox runtime airlock drives, 0.1.11, with the MicroVM driver and its gateway running (see below). |
| Docker | To build the sandbox image. OpenShell starts sandboxes from the local image by name. |
| `uv` | Runs airlock, which needs Python 3.14 or later. |
| git 2.44 or newer | airlock runs git with `--no-lazy-fetch`, which older git does not know; `airlock check` says so. |
| A Claude subscription token | A file holding the token alone, at `~/.config/airlock/claude-token`. It goes to an OpenShell provider, never into a sandbox. A Console API key works too, at `~/.config/airlock/api-key` (the `toy-key` lane). |
| `gh`, logged in to GitHub | The host pushes and opens pull requests through it; no GitHub credential enters a sandbox. |
| A GitHub repository of your own | For the toy to build into (below). |
| Or: `glab`, logged in to a GitLab host, and a project there | In place of `gh` and GitHub, for a GitLab lane (below). |

**OpenShell** runs each sandbox as a small virtual machine with its own kernel, and provides the gateway every sandbox's network traffic passes through, which adds the model's credential on the way out. airlock was used with OpenShell 0.1.11, installed by its official script as the Homebrew formula `nvidia/openshell/openshell`, the gateway running as a Homebrew service, and the MicroVM driver switched on in the gateway's configuration (`compute_driver = "vm"`), which needs `mke2fs` from Homebrew's `e2fsprogs` ([the set-up used](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-03-openshell-sandbox-check.md#set-up)). Installing OpenShell is not covered here. What airlock relies on in it is in [OpenShell notes](openshell-notes.md). On a network that intercepts TLS, the gateway must trust the network's certificate authority too: see [Operating](operating.md), "The gateway on a network that intercepts TLS".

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

Every sandbox starts from one local image, `airlock-base:dev`, holding Claude Code and the harness that runs the hidden tests. A lane file can name another with `base_image` ([The base image](interfaces.md#the-base-image)). Build it once, and again when `airlock check` says the harness changed. The same command builds airlock's reader layer on it, `airlock-reader:...`, which the readers of an agreement lane start from:

```
uv run airlock-sandbox build-image
```

## Point the toy lane at your repository

A **lane** is one project's settings on the host: its repository, the specification folder handed to the worker, the hidden tests, the build command, the tickets, the credential, the budgets and the graph of stages. The toy's lanes are in `examples/toy/lanes.yaml`, beside its specification (`spec/`), hidden tests (`holdouts/`) and one ticket (`tickets/T-001.md`, "Write convert").

Both toy lanes name the toy repository. Change them to a repository of your own, and the commit identity to yours. Delete the lane you have no credential for: `check` and `run` refuse a lane file in which any lane's credential file is missing. If you keep the secret in a store, such as the macOS Keychain or `pass`, name a command that prints it in place of the file: `credential: {kind: subscription, command: [security, find-generic-password, -s, airlock-claude, -w]}`. It runs each time a worker starts.

```yaml
repo:       {forge: github, name: <owner>/<repo>, base: main}
commit:     {name: airlock worker, email: <your no-reply address>}
```

airlock itself needs only a repository it can clone, with the `base` branch (`main` here) holding at least one commit. The toy ticket needs more, because it tells the worker to follow the build rules in `README.md` and to read `spec/SPEC.md`, and the lane builds with `sh build.sh`. Put these three on `main`:

- `README.md`, giving the build rules: Python 3, standard library only, nothing downloaded at build time or run time; `sh build.sh` must work from a clean checkout and leave `out/bin/convert` executable;
- `build.sh`, copied from `examples/toy/product/build.sh`;
- `spec/SPEC.md`, copied from `examples/toy/spec/SPEC.md`. The worker is also handed the lane's specification folder, beside the repository; this copy is the one the ticket names.

The toy lane says `pipelines: ignore`, so keep GitHub Actions off for it: workflows already on the base branch run the worker's scripts when its branch is pushed, and `airlock check` says so when Actions is on. A real project's lane leaves `pipelines` out or says `gate`, which makes those runs part of the repair loop ([the lane file](operating.md#the-lane-file)).

A GitLab project works in place of GitHub: `examples/toy/lanes-gitlab.yaml` is the toy lane for gitlab.com, with the project's path as `OWNER/airlock-toy` to replace. The host needs `glab` logged in to the host (`glab auth login --hostname gitlab.com`). Every push carries `ci.skip`, so no pipeline runs while the worker iterates; opening the merge request starts the project's own merge-request pipeline if it has one; on a pass airlock makes sure one has run, or says in the pull request why not ([the pipeline rules](operating.md#the-lane-file)). On 9 December 2026 the toy ticket passed end to end on gitlab.com (`engine/tests/test_real_gitlab_toy.py`), and a handed-back draft and `airlock feedback` were run there by hand; a self-hosted instance, an older GitLab and a pipeline whose jobs really run have not been tried.

A local bare repository works in place of GitHub: `repo: {forge: local, name: <path to bare.git>, base: main}`. Its pull requests are entries in `airlock-pull-requests.json` inside it ([interfaces](interfaces.md#the-engine)).

## Try the hidden tests against stubs

A ticket lane starts only once its hidden tests, as they are now, have been tried against trivial stub programs and every scenario failed on them where it should: a test that passes anything proves nothing ([how they are proved](your-project.md#how-they-are-proved)). Do it once for the toy, and again whenever its hidden tests change:

```
uv run airlock stubs --lanes examples/toy/lanes.yaml --lane toy
```

It starts one test sandbox with no network, calls no model, and ends `stubs-1: passed`. The pass is recorded in the ledger by the hidden tests' hash, so it counts for every lane in the file with the same hidden tests, `toy-key` too. Until it is done, `check` and `run` say: `lane toy: no stubs run has passed on the hidden tests as they are now; run airlock stubs --lane toy`.

## Check the lane

`airlock check` reads the lane file, its graphs and its tickets, asks Docker about the image and the forge about the repository, and starts nothing:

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

This calls the model and opens a pull request:

```
uv run airlock run --lanes examples/toy/lanes.yaml --lane toy --once
```

It runs the first ticket with no run yet, printing a line per event: a time and two spaces for the engine's lines, a time and `>` for the worker's. The run is named after the ticket and a counter, `T-001-1`, and its branch is `ticket/T-001-1`. It ends with one line: `T-001-1: passed`, `T-001-1: failed: REASON` or `T-001-1: stopped: REASON`. Exit status 0 means passed, 1 failed, 2 stopped for a person or could not start. Without `--once`, airlock goes on to wait for you to merge or close the pull request, and then starts the next ticket ([Leaving a lane running](operating.md#leaving-a-lane-running)).

A pass opens a pull request on your repository, with the ticket, a table of the gate's criteria, the iterations, time and cost, and the worker's own summary. airlock never merges: review it and merge it yourself. [Your project](your-project.md#reviewing-a-pull-request) says what to look for.

To watch it in a browser instead, run `uv run airlock serve --lanes examples/toy/lanes.yaml` in another terminal and open `http://127.0.0.1:8470/` ([Watching a run in the browser](operating.md#watching-a-run-in-the-browser)).

Run files go in `examples/toy/.airlock/`, which holds a `.gitignore` of its own so nothing there is committed.

The toy shows the machinery working, not a clean test: its hidden tests are public in this repository, and its lanes leave the worker's web search on.

## What it costs

On 5 December 2026 the toy ticket passed at its first iteration on both lanes: on the subscription in 1 min 27 s, at $0.09 by Claude Code's own figure at API prices, which a subscription does not bill per run; on an API key in 1 min 16 s, for $0.07 of real spend ([the runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-05-piece3-engine-proof.md#the-real-runs)). The toy ticket last ran end to end on 7 December 2026, five times on the subscription, each passing, for $0.08 to $0.10 at API prices ([the runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#what-the-real-runs-showed)). Each toy lane allows a ticket $2.00 (`ticket_usd`) and four iterations.

To see a run's time, tokens and cost stage by stage:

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
| `check` says the sandbox image is not built, or holds an older harness | `uv run airlock-sandbox build-image` (with `--name` and the image's name, if the lane file names a `base_image`), then `check` again |
| `check` says no stubs run has passed on the hidden tests | `uv run airlock stubs --lanes examples/toy/lanes.yaml --lane toy` (above) |
| `check` says `credential file not found` | Put the credential at the path the lane names, or delete that lane |
| `check` says `credential command's program not found` | Install the program, put it on `PATH`, or name it by its absolute path |
| A run stops `misconfigured` naming the credential command | Run the command yourself to see what it prints; airlock never shows its output |
| `stopped: login_rejected` | The model's token, or GitHub's login, was refused; the detail says which. Replace the token file's contents, or log in again with `gh`, then `airlock resume RUN` |
| `stopped: forge_unreachable` | GitHub could not be reached after three retries; check `gh auth status`, then resume |
| `stopped: usage_limit` | The subscription's usage limit was reached; resume once it resets |
| `stopped: model_refused` | The model declined to do the ticket. Resume to try once more, or change the ticket's words or the model |
| `run` says `no ticket is waiting` | T-001 has run already. Name it to run it again: `... --lane toy T-001` |
| `failed: attempts_exhausted` | Four iterations did not pass. The toy lanes have no hand-back stage, so no pull request is opened; `airlock report RUN` shows what each iteration did |
| Ctrl-C, or a closed terminal | The sandboxes are closed on the way out. `airlock resume RUN` carries on |

Every stop and its fixed response is in [Operating airlock](operating.md#when-a-run-stops).

## Next

- [Operating airlock](operating.md): the lane file, each command, budgets and the meter, reading a pull request.
- [Your project](your-project.md): what a project of your own must supply.
