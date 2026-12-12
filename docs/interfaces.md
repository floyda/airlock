# Interfaces

The formats and command lines every part of airlock agrees on.

- [A hidden-tests folder](#a-hidden-tests-folder)
- [The manifest, `airlock.yaml`](#the-manifest-airlockyaml)
- [A scenario](#a-scenario)
- [Twins](#twins)
- [Generators](#generators)
- [The scorecard](#the-scorecard)
- [How the program under test is run](#how-the-program-under-test-is-run)
- [Commands](#commands)
- [A held-open worker](#a-held-open-worker)
- [The engine](#the-engine)
  - [The live view](#the-live-view)
  - [A lane file](#a-lane-file)
  - [A joint lane](#a-joint-lane)
  - [A ticket](#a-ticket)
  - [A graph](#a-graph)
  - [Feedback on a run](#feedback-on-a-run)
  - [What may cross to a worker](#what-may-cross-to-a-worker)
  - [The ledger](#the-ledger)
  - [Faults](#faults)
  - [The watchdog](#the-watchdog)
  - [Resuming](#resuming)
  - [Stray sandboxes](#stray-sandboxes)
  - [What a worker, or a build, cannot do](#what-a-worker-or-a-build-cannot-do)

## A hidden-tests folder

```
airlock.yaml      the manifest
scenarios/*.yaml  one hidden test per file
fixtures/         input files and expected-output files
twins/            fake dependencies (executables)
checkers/         hidden checkers (executables; any folder will do, the manifest names each path)
generators/       executables that print scenarios
broken/           broken builds (built folders)
```

Every path written in these files is relative, uses `/`, and stays inside its folder. `..` and absolute paths are refused.

A symbolic link anywhere in the folder is refused, and so is a `scenarios/*.yml` file (name it `.yaml`).

In every YAML file, and in what a generator prints, a key given twice in one mapping is refused.

## The manifest, `airlock.yaml`

```yaml
project: toy-converter            # a name
criteria: [AC-01, AC-02]          # every criterion a scenario may name
entry_points:                     # name -> path inside a built folder
  convert: bin/convert
twins:                            # name -> executable in this folder (optional)
  rates: twins/rates
checkers:                         # name -> executable in this folder (optional)
  verifies: checkers/verifies
generators:                       # executables in this folder (optional)
  - generators/rounding
broken_builds:                    # optional
  - name: fixed-rate
    path: broken/fixed-rate       # a built folder inside this folder
    must_fail: [AC-04]            # criteria this build must not meet
stubs:                            # optional: the project's own stub builds
  - name: accepts-everything
    path: stubs/accepts-everything  # a built folder inside this folder
may_pass:                         # optional: a written scenario that may pass a stub
  - {scenario: ac05-bad-amounts, stub: exit-2-stderr}
```

`stubs` and `may_pass` are read only by `airlock-harness stubs` ([Commands](#commands)). A stub's folder must exist, and its name may not repeat or be one of the built-in stubs'. A `may_pass` entry must name a written scenario, not a generated one (a generated scenario's id can change with the seed), and a stub that is built in or listed under `stubs`.

Names (project, criteria, entry points, twins, checkers, broken builds, scenario ids) are 1 to 64 characters from `A-Z a-z 0-9 . _ -`, starting with a letter or digit.

## A scenario

```yaml
id: convert-uses-live-rate
criteria: [AC-04]
twin_env:                          # optional: settings for a twin
  rates: {TWIN_RATES: '{"GBP EUR": "1.17"}'}
steps:
  - run: convert                   # an entry point
    args: ["--from", "GBP", "--to", "EUR", "10"]
    stdin: ""                      # text sent on standard input
    env: {RATES_CMD: "{twin:rates}"}
    files: {in.txt: data/in.txt}   # name in the working folder <- fixtures/ path
    timeout: 2                     # seconds; default 10, at most 600
    save_stdout: out.json          # keep standard output for a later step
    expect:
      exit: 0
      stdout: {json: {amount: "11.70", currency: "EUR"}}
      stderr: {exact: ""}
      files: {out.json: {file: expected/out.json}}
      twin_calls: {rates: [{args: ["GBP", "EUR"]}]}
```

- Only `id`, `criteria`, `steps` and each step's `run` are required.
- At least one step must expect something (`exit`, `stdout`, `stderr`, `files` or `twin_calls`); a scenario, written or generated, that expects nothing is refused.
- Every argument is a string: write `"10"`, not `10`.
- Each scenario gets a fresh, empty working folder. The entry point runs with that folder as its current directory. Files persist between the steps of one scenario.
- The entry point's environment is `PATH`, `HOME` and `TMPDIR` (both the working folder), `LANG=C.UTF-8`, plus the step's `env`.
- Placeholders, in `args` and `env` values: `{twin:NAME}` is the path of an executable that stands in for that twin; `{work}` is the working folder.
- A match is exactly one of: `not_empty: true` (at least one byte, whatever it is; for "prints a message"), `exact` (the bytes of this text), `json` (equal as JSON; member order and whitespace ignored; `1` and `1.0` are equal, `1` and `true` are not), `json_has` (the output is a JSON object holding every member named; a named member that is an object is checked the same way, and everything not named is ignored; a list is compared whole), `file` (the bytes of a file in `fixtures/`, as it was when the folder was loaded: the harness reads every fixture once, before any scenario runs), `check` (the name of a checker in the manifest, which judges the bytes; see Checkers).
- Output that holds `NaN`, `Infinity` or a key twice in one object is not JSON. A `json` expectation must hold only JSON values: quote dates (`"2026-12-04"`), and no sets, binary, `.nan`, `.inf` or keys that are not text.
- A file named in `expect.files` must be a regular file the program left in the working folder. A link (even to the right content), a FIFO or a folder there fails the step; the harness never follows a link in the working folder. Files the harness writes there (`files`, `save_stdout`) replace whatever the program left at that name.
- A step's matches are judged in this order: `exit`, `stdout`, `stderr`, `files`, `twin_calls`. The first that fails gives the reason, and a checker runs only when every match before it has held.
- `twin_calls` lists the calls a twin must have received **during that step**, in order. Each entry may give `args`, `stdin`, both or neither. `[]` means the twin must not be called.
- Anything not listed here is refused.

## Twins

A twin is an executable. The program under test is handed a stand-in that passes each call to the harness, which records it and runs the twin: same arguments, same standard input, and the twin's output and exit status come back unchanged. `twin_env` adds environment variables for the twin. A twin runs unsealed, with the harness's rights, in a working folder of its own that the program cannot reach; a twin must never read or write a path inside the build's working folder, nor any path the program names.

A twin must be called by the program or by a process it started that is still its descendant when it calls. The harness takes the caller from the socket and follows its parents up to the step's program; any other caller is refused: its connection is closed unanswered, it is not recorded, the twin does not run, and the stand-in exits 70 with one line on standard error (`twin call refused: …`). That refuses a process left running by an earlier step or scenario, and also one the program detached itself (a double fork, `nohup` or `setsid` in a subshell that exits, a daemon): a product that calls its twin from such a process will see its calls refused. Running the stand-in directly, through `sh -c`, or from a background child the program keeps is fine. A process id that passes to another process cannot carry a call: on Linux the caller is held by a pidfd taken from the socket, and the program, the harness's own child, is not reaped until the step is over, so its id stays its own. A call counts only while both are alive and the chain between them reads the same twice; once the program has ended, no call counts. On a Mac, where the harness's own tests run and nothing is sealed, the caller is checked by its process id only. A call made before the harness has the program's id waits for it; with no step running, every call is refused. Each refused connection is counted in the scenario's `refused_calls` and changes no result. If the harness cannot check callers at all (no pidfds, `/proc` hidden or unreadable, no thread to serve a call), the step is an `error` (`the harness could not check who called a twin`), never a pass.

A twin that exits with status 70, is ended by a signal, cannot be started, or runs longer than 30 seconds has failed, and so has a twin still running when its step hits the time limit: the scenario's result is `error`, not `fail`, and the reason names the twin (`twin rates failed`, `twin rates did not finish`). A program that stops waiting for a twin, or kills its stand-in, and then finishes its step in time has made its own choice: that is not an error, and the call still appears in `twin_calls`.

## Checkers

A checker judges output whose right answer is a property, not a value: a signature that must verify, cases that each declare their own result, a list in any order. It is an executable in the hidden-tests folder, named in the manifest's `checkers`, and a match names it: `stdout: {check: verifies}`, or `files: {cases.json: {check: agrees}}`. `validate` refuses a `check` that names a checker not listed, in written and generated scenarios alike, and a listed checker that is missing or not executable.

- **Input.** The bytes being judged come on standard input: the step's standard output or error, or the file as the harness reads it for any match, with the same 16 MiB limit. A file that is missing, too large or not a regular file fails the step before any checker runs. A checker gets no arguments and no path into the program's working folder.
- **Verdict.** Exit status `0`: the match holds. `1`: it does not, and the reason is `stdout: checker verifies said no` (or `stderr: …`, `file cases.json: …`). Any other status, a signal, a failure to start, or a run past 60 seconds is no verdict: the scenario's result is `error`, never a pass, with a reason such as `file cases.json: checker agrees failed (exit status 3)`, `… failed (signal 9)`, `… could not be started` or `… timed out`.
- **What is kept.** Nothing a checker prints. Both its streams go to `/dev/null`, so its words are in no scorecard and reach no worker. Its verdict decides the scenario's result, and so moves the counts a worker is told, as any match does.
- **How it runs.** Through the same launcher as the program under test, and sealed wherever the program is (see How the program under test is run). Sealed, it can read and run the system folders and the hidden-tests folder, and write only a fresh folder of its own. That folder sits beside the program's working folder, never inside it, and is removed when the checker ends. It is also the checker's working folder, `HOME` and `TMPDIR`. Its environment is `PATH`, `HOME`, `LANG=C.UTF-8` and `TMPDIR`; none of the step's `env` reaches it. It has the program's file-size limit, a process group of its own, and the whole group is killed when it ends or runs out of time. Its run time counts in the scenario's `duration_s`; the step's `timeout` is the program's alone. A sealed run whose checker cannot be sealed is an `error`, never an unsealed check.
- **What a checker must be.** Small, and wary of its input: the bytes come from the program under test, which may craft them to exploit a bug in the checker's parser. The seal stops an exploited checker writing the scorecard or reaching the program's folder, but not exiting `0`. And deterministic: the same input must give the same verdict, as a generator must give the same output for a seed. The harness runs a checker once and does not check this; `mutants` is where a checker that wrongly accepts or rejects shows up.

## Generators

A generator is run as `<generator> <seed>` with the hidden-tests folder as its current directory. It prints scenarios to standard output as a YAML stream (documents separated by `---`) and exits 0. The same seed must give the same output. Its output is limited to 16 MiB and its run to 60 seconds; when it ends, any process it left behind is killed.

`validate` runs every generator twice with seed 0 and checks what it prints like a scenario file; a generator that fails, prints anything that is not valid scenarios, or prints different bytes the second time makes `validate` exit 2, naming the generator. `run` and `mutants` run them once with their seed.

## The scorecard

```json
{
  "schema_version": 1,
  "harness_version": "sha256:...",
  "project": "toy-converter",
  "holdouts_hash": "sha256:...",
  "build_label": "abc123",
  "seed": 0,
  "sealed": true,
  "started_at": "2026-12-04T10:00:00+00:00",
  "duration_s": 1.2,
  "scenarios": [
    {"id": "convert-uses-live-rate", "criteria": ["AC-04"], "result": "pass",
     "step": null, "reason": null, "refused_calls": 0, "duration_s": 0.05}
  ],
  "criteria": {"AC-04": "met"}
}
```

- `harness_version` is a hash of the harness's own source: the names and contents of the package's `.py` files. An image carries the same figure as a label, so a scorecard says which harness judged it.
- `sealed` says whether the program under test ran sealed. A run without `--seal` on a machine that cannot seal (a Mac) says `false`, so it is never mistaken for a sealed one.
- A scenario's `result` is `pass`, `fail` or `error`. `step` (counted from 1) and `reason` are set when it is not `pass`.
- `refused_calls` counts the connections to the scenario's twins that the harness refused because they came from neither a step's program nor its descendants (see Twins). It is for the operator, and never changes a result.
- A criterion is `not_tested` with no scenarios; `not_met` if any of its scenarios failed; otherwise `error` if any could not be judged; otherwise `met`.

## How the program under test is run

Wherever the kernel has Landlock at ABI version 6 or later, the version the seal was proven on (every airlock sandbox has it), the harness starts the program under test sealed. It can read and run the system folders and the built folder, read its twins' stand-ins, and write its own working folder. Everything else is refused by the kernel with "permission denied": the hidden tests, the expected outputs, the scorecard, the harness's own folder, `/tmp`. Whatever the program starts is sealed with it. `airlock-harness run --seal` (which the sandbox launcher always passes) exits 2 rather than run a program it cannot seal, with the line `airlock-harness: seal_unavailable: …` on standard error saying why (no Landlock, or an ABI older than 6); without the flag, on a kernel with no Landlock such as a Mac's, the program runs unsealed.

A checker is sealed wherever the program is, with the hidden-tests folder in place of the built folder (see Checkers). It never sees the program's working folder.

Twins are not sealed. The stand-in handed to the program is a client: the harness itself records the call and runs the twin, with its own environment and the scenario's `twin_env`. The program's environment does not reach a twin.

What a sealed program can still do:

- Leave a process running after its step. A sandbox refuses a signal to a process group, so the harness kills only the program it started. Anything that program started lives, sealed, until the sandbox is deleted.
- Through such a process, try to call the twins of later scenarios. The harness refuses it, since it is not the later step's program or its descendant, and the refusal is counted in that scenario's `refused_calls`.
- Use up the sandbox's memory, disk or process table. The run then ends as a fault, never as a pass.
- Kill the harness. The test stage then leaves no scorecard, which stops the run as a fault in the tests.

## Commands

```
airlock-harness validate <hidden tests>
airlock-harness run --holdouts <dir> --build <dir> --out <file> [--build-label TEXT] [--seed N] [--seal]
airlock-harness mutants --holdouts <dir> --good <dir> [--seed N] [--seal]
airlock-harness stubs --holdouts <dir> [--seed N] [--seal]
```

| Command | Exit 0 | Exit 1 | Exit 2 |
|---|---|---|---|
| `validate` | The folder is well formed and every generator works | | It is not; the problems are on standard error |
| `run` | Every criterion is `met` | Some criterion is `not_met` or `not_tested` | The folder is malformed, or some criterion is `error` |
| `mutants` | The good build meets everything and every broken build is caught | Otherwise | Malformed folder, or an `error` anywhere |
| `stubs` | Every scenario fails on every stub, or passes only where `may_pass` allows | Some scenario passes a stub it may not | Malformed folder, or an `error` on any stub (an error is not a proof of failure, and wins over a pass) |

Any fault in the harness itself (an unreadable folder, an `--out` that cannot be written) also exits 2, with one line on standard error.

`mutants` prints a JSON report: `{"ok": bool, "error": bool, "good": {"ok": bool, "criteria": {...}}, "broken": [{"name", "must_fail", "caught", "criteria"}]}`. A broken build is caught when every criterion in its `must_fail` is `not_met`.

`stubs` needs no good build. It runs every scenario, written and generated with the seed, against each built-in stub and then each of the project's `stubs`, as `mutants` runs a broken build (and `--seal` is the same). Each built-in stub is made fresh in a temporary folder, with its script at the path of every entry point; nothing is written into the hidden-tests folder, and the temporary folder is removed when the command ends, after an error too. It prints a JSON report: `{"ok": bool, "error": bool, "stubs": [{"name", "passed": [{"id", "allowed"}], "errored": [id, ...]}], "proved": [criterion, ...]}`. `passed` lists every scenario that passed that stub, an allowed one marked `"allowed": true`. A scenario fails if any of its steps fails. `proved` lists each criterion where every scenario that names it failed on every stub; a criterion no scenario names is left out.

The built-in stubs are fixed by name: a change to one is a change of meaning. Each is a `#!/bin/sh` script, mode 0755, using no command but `cat`:

| Name | What it does |
|---|---|
| `exit-0` | prints nothing, exits 0 |
| `exit-1` | prints nothing, exits 1 |
| `exit-2-stderr` | prints `stub` to standard error, exits 2 |
| `echo` | copies standard input to standard output, exits 0 |
| `empty-json` | prints `{}`, exits 0 |

```
airlock-sandbox build-image [--name NAME] [--build-arg KEY=VALUE]...
airlock-sandbox check-image NAME
airlock-sandbox validate --source <dir> --build-cmd <shell command> --built-dir <relative path> --holdouts <dir> --out <dir> [--label TEXT] [--seed N] [--mutants]
airlock-sandbox worker --repo <dir> --spec <dir> --out <dir> [--token-file FILE] -- <command...>
```

`build-image` builds the base image every sandbox starts from, from `images/Dockerfile`, and labels it `airlock.harness_hash` with this checkout's harness. `--name` names the image it builds; without it, `AIRLOCK_IMAGE`, else `airlock-base:dev` (see [the base image](#the-base-image)). Each `--build-arg KEY=VALUE` goes to `docker build` as it is, after airlock's own `HARNESS_HASH`, which may not be given: the label must say what the image holds. A name that is not an image name, or a build argument that is not `KEY=VALUE`, is a usage error (exit 2) and nothing is built.

`images/Dockerfile` takes two build arguments besides `HARNESS_HASH`: `BASE`, the image it starts from, and `UV_IMAGE`, where uv is copied from. Each defaults to the pinned digest a build with no arguments has always used. Any `*.crt` or `*.pem` file in `images/extra-ca/` that holds a certificate in PEM form is added to the image's system store straight after `ca-certificates` is installed, under its own full name (`a.pem` becomes `a.pem.crt`). Any other file there is named as not taken; a file holding a private key stops the build before anything is added. The folder and the script that reads it are mounted for that one step, not copied, so neither is in any layer of the image. The added authority stays in the finished image's system store, so curl, git and Python in a sandbox trust it. `SSL_CERT_FILE` and `NODE_EXTRA_CA_CERTS` point uv and npm at that store for the build's own steps only: they are build arguments, not `ENV` lines, so the image's environment is unchanged ([Operating airlock](operating.md#the-lane-file) says when this is needed). `images/tests/test_docker_extra_ca.py`, marked `docker`, checks the step with a throwaway certificate authority and a local HTTPS server, for Python, uv and npm. Each fetch is made in a build step, as the real build's downloads are. The local server, standing in for a package index, answers 404 to everything: the tests prove the TLS handshake is trusted, not that an install works. A full base build from a tag is not in any suite: it takes a long time and needs the owner's go-ahead.

`check-image NAME` checks that an image on this machine holds this checkout's harness, in two ways: its `airlock.harness_hash` label, and the harness's own figure for its source, worked out by running the harness inside the image with no network (the same check a lane's layer build makes). The second matters because a layer on top can change or replace a label. It prints `NAME: holds this checkout's harness` and exits 0, or prints why not on standard error and exits 1. It never pulls: an image that is not on the machine is a failure that says so.

Tests marked `docker` build and run small Docker images on this machine, and are left out of the default run. Run them with `uv run pytest -m docker`. They never pull: they need a small image with Python 3.14 already on the machine (`python:3.14-slim` unless `AIRLOCK_TEST_SMALL_IMAGE` names another), and for the uv and npm checks the pinned uv image and a Node image with `update-ca-certificates` (`node:22` unless `AIRLOCK_TEST_NODE_IMAGE` names another). Each skips, saying why, when what it needs is not there. `images/tests/test_docker_check_image.py` runs `check-image` on one image whose harness is this checkout's and on one whose harness differs although its label says otherwise.

`validate` writes `scorecard.json`, `build.log` and (with `--mutants`) `mutants.json` into `--out`. `build.log` is the build's output as it came, standard output and error together, written through a cap: past 4 MB it holds the first and the last 2 MB around a `[cut]` line. Nothing a command in a sandbox prints is ever held whole on the host: `exec` keeps the first and last half megabyte of each stream, and a streamed line longer than 8 MB is handed over cut, ending ` [cut]`, with the rest of it dropped. It exits with the harness's status, or 3 when the build command fails, or 2 when a sandbox step fails. When the test stage leaves no scorecard, the error on stderr ends with the last line the harness printed. That line can name a hidden test, so it is for the operator and is never passed to a worker. Called from Python, `validate` takes a `source` folder or a git `bundle` (cloned inside the build sandbox), `on_start(role, name)`, called before the build and the test sandbox are created, `test_limit`, the harness run's time limit in seconds, and `max_mb`, the largest the packed output folder may be, in megabytes of archive (200 by default; larger is a failed build). The built folder passes from the build sandbox to the test sandbox as one archive that the host stores and never opens. It is packed, after the build, into a folder with a random name made then, through a byte limit, so the archive is never more than the cap and one byte however large or sparse the output; an archive over the cap is refused inside the build sandbox and never taken out. It is then read out through `openshell sandbox exec` with a second limit on the host, which ends the transfer past the cap, so a process the build left running cannot make the host take in more. A step on the output that fails while the build sandbox is still Ready is a failed build; only a sandbox that is no longer Ready is a sandbox fault. In the test sandbox the archive is unpacked first, before the hidden tests arrive, by GNU tar run under the harness's own seal (`python -I -m airlock_harness.sealed --seal`), which may read the archive and write under `/sandbox/built` and nowhere else. If that launcher cannot seal tar (or cannot start it), the build is not blamed: it is the same fault as a harness that cannot seal at the test stage (`seal_unavailable`, or no results for another reason), and the launcher's words go to `harness.log`. A refusal by tar itself is a failed build.

`worker` writes `stdout.txt`, `stderr.txt` and `repo/` into `--out` and exits with the command's status. It is a tool for trying a worker by hand, not on the engine's path, and its copy-out is not hardened as the engine's is: the whole repo comes out as one archive with no size limit and is unpacked on the host (through tar's data filter), and the token scan reads the copied `.git` through a repository the host makes, never running git in the copy. Five things a caller must know:

- `--out/repo` must not exist beforehand; if it does, nothing runs and the exit status is 2.
- The token never enters the sandbox. The launcher hands it to an OpenShell provider, which the gateway keeps until `openshell provider delete airlock-model`; the sandbox holds a placeholder, and only Claude Code's requests to the model API get the real value. With no token file the sandbox has no network at all. The next two points are a backstop.
- Every copy of the token in the command's output is replaced with `<redacted>` before the files are written, and in any error message.
- If the token is found anywhere in the repo that comes back (file contents, names, link targets, git objects), `repo/` is **withheld**: it is not written, a line on stderr says why, and the exit status is still the command's. A caller must check that `repo/` exists and not rely on the exit status. The design said "scrubbed"; withholding is what was built, because a scrubbed repo cannot be trusted.
- If the command times out, `--out` is left with none of the three, and the exit status is 2.
- If the command finished but the repo cannot be copied out (for example the sandbox died during the run), `stdout.txt` and `stderr.txt` are still written, redacted as above, there is no `repo/`, and the exit status is 2. The error on stderr says why the sandbox was not Ready, when OpenShell can tell: its phase, exit code, and the reason and message of each condition that is not true. The same text is added to any sandbox error from `validate`.

Inside a worker sandbox the repo is at `/sandbox/repo` (the command's current directory) and the spec at `/sandbox/spec`.

## A held-open worker

`airlock_sandbox.session.open_worker(spec=, repo= or bundle=/branch=/identity=, credential=, on_start=)` starts a worker sandbox and returns a session. The repo is either a folder, uploaded as it is, or a git bundle that the sandbox clones on the named branch, with the given name and email to commit as; the engine always hands over a bundle. The caller must `close()` the session; closing deletes the sandbox.

- `run(command, timeout=, on_line=)` runs a command in `/sandbox/repo`. It may be called any number of times. With `on_line`, each line of standard output is handed over as it arrives. Output is redacted for the credential before the caller sees it, line by line; the credential holds no line break.
- A command still running at its time limit is ended inside the sandbox, one process at a time, and `run` returns with `timed_out` set. The sandbox stays up.
- `end(timeout=10)` ends the running command now, from any thread: it ends the session's own local `openshell sandbox exec` process, so a `run` in progress on another thread returns at once (with a non-zero status), then ends the command's tree in the sandbox with the same script as a timeout, given `timeout` seconds. It never raises, and is harmless with nothing running, twice, or on a sandbox that is gone. `kill()` still deletes the sandbox.
- `openshell.delete(name, timeout=120)` gives the ask whether the sandbox is there and the delete itself `timeout` seconds each; it never raises and reports a failure on standard error.
- `pull_repo(dest)` copies the repo out and scans it. It returns `None`, or the reason the repo was withheld. It is what `airlock-sandbox worker` uses, and it is not hardened: the whole tree comes out as an archive with no size limit and is unpacked on the host (through tar's data filter). The engine never calls it.
- `pull_commits(dest, base)` is how the engine takes a worker's commits. In the sandbox, with the sandbox's git, it makes one bundle of what the repo's `HEAD` brings beyond `base` (the commit the host handed over): `git bundle create <file> HEAD ^<base>`, which names `HEAD` alone and needs only commits the host has. That one file comes out through the same byte-capped read as the built archive, at most 200 MB (`BUNDLE_MB`). It returns `None`, with `dest` holding the bundle or, when `HEAD` brings nothing new, not existing; or a fixed reason when the worker's doing stops it (commits over the cap, or a repo the bundle cannot be made from while the sandbox is Ready). A sandbox that is no longer Ready raises. The working tree, the worker's `.git` and its settings never leave the sandbox.
- The engine takes from the bundle only new commits built on its branch: `HEAD` must be a commit the host's clone does not have yet, and every commit the bundle leaves out must be the branch's tip or under it. So a worker cannot name another branch's commit, nor build on one. Git on the host, the fetch and the scan alike, runs with `GIT_ALLOC_LIMIT=600m`: a delta's result is built whole in memory, and past the limit git stops; that is the worker's fault (`the worker's bundle asks git for more memory than the host allows`).
- `scan(clone, before, after)` checks the commits `after` brings beyond `before`, once fetched into the host's own repository, for the credential: commit messages, trees (so every name) and file contents, read as a stream from `git rev-list --objects | git cat-file --batch` run in that repository with no hooks and no lazy fetch. It returns `None`, or the reason they are withheld; with no credential, `None`.
- `state()` returns why the sandbox is not Ready, or `""`.
- `beat()` touches a heartbeat file in the sandbox and returns `True`, or `False` when the supervisor's process is gone (a worker that means harm can kill it; the engine should count that as `worker_crashed`, the worker's misconduct). It cannot see a supervisor the worker replaced, since the worker can write the file that names it. A supervisor started with the sandbox ends the running command, and any Claude Code process, when that file has not been touched for `stale_after` seconds (120 by default, counted from opening, idle time included), and leaves a marker that `stale()` reports. Starting a command touches the file and clears the marker, so `stale()` speaks of the latest command. The supervisor runs as the worker's own user, so it guards against a dead or sleeping engine and not against a worker that means harm.
- `stale()` says whether the supervisor ended a command for want of a heartbeat.
- `kill()` deletes the sandbox at once, with whatever is running in it.
- `on_start` is called with the sandbox's name before the sandbox is created, so a caller can record it while there is nothing to lose. A name whose sandbox never came up is harmless to delete.
- Errors a session raises are redacted for the credential too, as its output is.

## The engine

```
airlock check   [--lanes FILE]
airlock images  [--lanes FILE] --lane NAME
airlock init    PROJECT_DIR --lanes LANE_FILE [--lane NAME] [--no-contract]
airlock run     [--lanes FILE] --lane NAME [TICKET] [--quiet]
airlock status  [--lanes FILE] [RUN]
airlock watch   [--lanes FILE] [RUN]
airlock report  [--lanes FILE] RUN
airlock resume  [--lanes FILE] RUN [--quiet]
airlock feedback [--lanes FILE] RUN FILE [--quiet]
airlock list    [--lanes FILE]
airlock notify  [--lanes FILE] --test --lane NAME [--kind KIND]
airlock export  [--lanes FILE] [RUN] [--out FILE] [--html]
```

`--lanes` defaults to `lanes.yaml` in the current folder, except for `init`, which must be told. `RUN` is a run id; `status`, `watch` and `export` take the latest run when none is named.

| Command | What it does |
|---|---|
| `check` | Looks at the lane file, its graphs and its tickets, and starts nothing. Prints `FILE: nothing wrong`, or one problem per line on standard error. A sandbox image that is missing, has no harness label, holds a harness other than this checkout's, or that Docker cannot be asked about is a problem: the line names the image and says to build it with `airlock-sandbox build-image --name NAME` or to pull it and run `airlock-sandbox check-image NAME`, and `run` and `resume` start nothing until it is fixed. A lane whose dev or run image is not built for the definition now on its base branch is a problem: the line says to run `airlock images`. After `nothing wrong` it prints notes, each starting `note:`; a note never changes the exit status. One note says when the lane file is inside a git checkout one of whose remotes is the repository a lane (or a joint lane's input) runs: a worker's commit could change the lane file there. Only that checkout's own git config is read: a GitHub remote over https or ssh whose path is the lane's `OWNER/NAME`, a GitLab remote on the lane's host over http, https or ssh whose path is the project's full path, or a local remote that is the same path as the lane's bare repository. For a GitLab lane, `glab` missing or not logged in to the lane's host is a problem that names the command to run (`glab auth login --hostname HOST`); it is asked once a host, with 20 seconds to answer, and no answer is not a problem. The notes then say whether pipelines are on for the project and where its configuration lives (or that this could not be asked), that a configuration in another project or at an address is not guarded, what the lane's `pipelines` rule lets run, and what airlock does not guard (see [Pipelines on GitLab](#pipelines-on-gitlab)). |
| `images` | Builds the lane's dev and run images from the definitions on its base branch (or, with `footprint: {images: host}`, from the files on the host, asking no forge), checks the harness inside each, and prints their names. A lane with no `images` has nothing to build. |
| `init` | Writes a new project's skeleton into `PROJECT_DIR`: two image definitions that start from the airlock base, a build command that fails with `no build yet`, a copy of `docs/project-contract.md`, and a `.gitignore` holding `.airlock/` and `out/`. Writes the host's files at `LANE_FILE`: the lane file (its `spec` is `../spec` and its `holdouts` `../holdouts`, folders on this machine for the person to fill) and an empty `tickets/` folder beside it. Nothing the host takes its instructions from goes into the project's repository, where a worker's commit could change it, so a `LANE_FILE` inside `PROJECT_DIR` is refused, as is a `LANE_FILE` that is a folder or names no file (`.`, `..`). Writes over nothing and follows no symbolic link: if any of those files, or the `tickets/` folder, is already there, or either place fails a check, it writes nothing in either place. With `--no-contract` it writes nothing into `PROJECT_DIR` (which need not exist): only the lane file, whose `images` are kept beside it on the host (`footprint: {images: host}`), and the `tickets/` folder; the person writes the build command, the `.gitignore` and the two image definitions, as `docs/project-contract.md` says. |
| `run` | Runs the named ticket, or the first one with no run yet, and prints the live view (below) while it goes. It starts nothing while another ticket of the lane has a passed or handed-back run whose pull request is still open, or cannot be asked about: a ticket builds on reviewed work. A merged or a closed pull request holds nothing back. On a `local` forge a pull request is an entry in `airlock-pull-requests.json` inside the bare repository: it counts as merged once its branch is in the base branch, and it is closed by setting `"state": "closed"` on its entry, and a draft has `"draft": true`. A branch deleted from the bare repository before its pull request was counted as merged leaves that pull request open: close it by setting `"state": "closed"`. Naming the same ticket runs it again whatever its own pull request's state. Runs on another lane do not hold each other back, and neither `resume` nor `feedback` is held: each carries on work already started on its own branch. `--quiet` prints only the result line, `RUN: passed`, or `RUN: failed: REASON`, or `RUN: stopped: REASON`. |
| `status` | Where a run is: its state (and, after feedback, `round N (feedback given)`), stage, time and cost so far, and the address of the pull request it opened or found (delivered, or handed back as a draft). |
| `watch` | The status, then the live view of a run, until it closes. A run with no runner working on it is shown as far as it got, and `watch` returns. |
| `report` | Time, tokens and cost for each stage of each iteration, the total, faults, and the address of the pull request the run opened or found. For a run on a `cap: meter` lane, also the meter's total for the run over all days beside the ledger's sum; where they differ, the meter's is the one its hard cap counts. The meter is given two seconds; one that is down or slower is said to have not answered, and the report is printed all the same. |
| `resume` | Carries on a run that stopped or was cut short. Prints only what is new since it began, and the result line. `--quiet` prints only the result line. |
| `feedback` | Gives a run that has ended with a pull request (it passed, or a `hand_back` stage gave `handed_back`) the owner's answer in `FILE`, and carries the same run on in a new round (see "Feedback on a run"). Prints like `resume`. |
| `list` | Each ticket in each lane and the state of its latest run. |
| `notify --test` | Sends the lane file's receiver one made-up event and prints what became of it (see [Run notifications](#run-notifications)). Writes nothing to the ledger. |
| `export` | Writes a run's whole story to one file, as JSON or, with `--html`, as the replay page with the run inside it (see [Replays](#replays)), and prints `wrote FILE`. Opens the ledger for reading only and writes nothing under `.airlock/`. |

Exit statuses: `run` and `resume` exit 0 when the run passed, 1 when it failed, and 2 when it stopped for a person or could not start. `check` exits 0, or 2 with the problems on standard error. The other commands exit 0, or 2 when there is no such run (or no run at all). Whatever stops a command from doing its job (a lane file or ticket that cannot be used, an unknown lane, ticket or run, a run that another runner is working on, a ledger that cannot be read) is one plain message on standard error with status 2, never a traceback. Ctrl-C ends `watch` quietly with status 0, since stopping a viewer is not a failure; it ends `run` and `resume` with status 2 and the advice to carry on with `airlock resume` (the runner closes its sandboxes on the way out), and any other command with status 2. SIGTERM ends a command with status 143 and SIGHUP (a closed terminal) with status 129, both closing the worker sandbox on the way out. A ledger that cannot be written by `run` or `resume`, or read by a viewer, is reported as such. If the live view of a run fails, it prints one `~` note saying so and the run goes on. These messages are shown on the terminal only and are not recorded in the ledger. `status`, `watch`, `report` and `list` open the ledger for reading only; asked about a project where nothing has run, they say so and create nothing.

Run files live beside the lane file in `.airlock/`, which holds a `.gitignore` of `*` (written at every `run` and `resume`, if it is not there) so that no run file is committed by accident: `ledger.db`, and `runs/<run id>/` with `lock` (held while a runner works on the run), `clone.git` (the host's clone), a `trajectory-<seq>.jsonl` for each worker stage (what the worker printed), and a `stage-<seq>/` folder for each stage's other files (a worker stage's `work.bundle` (the ticket branch as one file), `spec/` (the copy of the host's spec folder it was handed), `stderr.txt` and `summary.md`, the worker's closing summary; `commits.bundle`, the worker's new commits as one file; `source.bundle` (the commit as one file) and the `validation/` folder with `build.log` and `scorecard.json`, and, when the test stage left no results, `harness.log`: the end of the harness's standard error, at most 1 MB, for the operator; it never goes to a worker). `<seq>` is the number of the stage's `stage_started` event. Scorecards never leave the host.

### The live view

`watch`, and `run` and `resume` unless quiet, print one line per event that is shown. The first nine characters of a line say where it came from:

- a time (`HH:MM:SS`) and two spaces: a line from the ledger (a stage starting or finishing, a sandbox, a fault, the result);
- the time, a space and `>`: something the worker did, taken from its trajectory (a tool it called, something it said, a tool call that failed);
- eight spaces, a space and `~`: a note from the viewer itself, such as how many actions it left out or that a trajectory was not read to its end.

A worker cannot make a line look like a ledger line: whatever it prints comes after its `>`. Text that did not come from the engine is cut to one plain line of 80 characters (200 for a fault's detail or a reason). Of the hidden tests the view shows only the count of criteria met.

### A lane file

```yaml
version: 1
base_image: registry.example.com/owner/airlock-base:1   # optional; see "The base image" below
lanes:
  NAME:
    repo:       {forge: github, name: owner/repo, base: main}   # forge: github, gitlab or local (name: path of a bare repo); allow_workflows: true lets a worker change CI configuration
    commit:     {name: ..., email: ...}      # the identity the worker commits with
    spec:       spec                         # a folder on the host, handed to the worker; relative to the lane file
    holdouts:   holdouts                     # the hidden-tests folder, on the host only
    build:      {command: "sh build.sh", built_dir: out, max_mb: 200}   # max_mb: optional
    tickets:    tickets
    credential: {kind: subscription, file: ~/.config/airlock/claude-token}   # or kind: api_key; or command: [...] in place of file; leave out for no model
    web_search: true                         # optional; false switches Claude Code's web search off for this lane's workers
    images:     {dev: images/dev.Dockerfile, run: images/run.Dockerfile}   # optional; see docs/project-contract.md
    packages:   [packages.example]           # optional; hosts the worker and build sandboxes may download from
    lock:       deps.lock                    # optional; the lock file's path in the repo
    review:     {max_added_lines: 1500}      # optional; the size of change the lane's reviewers take
    footprint:  {images: host, base_arg: BASE_IMAGE, branch: "feature/{ticket}-{counter}", body: plain, words: [airlock, worker], criteria: true}   # optional; see "Leaving no trace of the tool" below
    budgets:    {iterations: 4, ticket_usd: 2.00, stage_minutes: 30, cap: engine}   # cap: meter puts the hard cap at the gateway; then hard_usd (default 1.5 x ticket_usd); pipeline_minutes under pipelines: gate
    pipeline_log: {lines: 200, job_kb: 16, total_kb: 64}   # pipelines: gate only; how much of a failed job's log may cross
    graph:      default
graphs:
  default: [...]
```

`spec`, `holdouts`, `tickets`, the credential file (not a credential command's program) and a local `repo.name` are relative to the lane file unless absolute or starting with `~/`; `build.built_dir` is a relative path inside the repository with no `..`. `spec` is a folder on the host, never the repository's own: no worker's commit can change what a later worker is told. It is copied whole into each fresh worker's sandbox, so it must hold no symbolic link, and at most 10,000 files and 64 MB (a worker stage that meets a link or a folder past either limit stops as `misconfigured`, and nothing is started). It may hold nothing a worker may not see: asking the file system (so links, `..` and, where the file system ignores it, letter case cannot hide one folder in another), `airlock check` refuses a spec folder that is or holds the lane file's folder (where the run records are), is inside or holds any lane's hidden tests, or holds any lane's credential file or tickets folder; and a worker stage whose run folder is inside the spec folder stops as `misconfigured` before anything is handed over. A github `repo.name` is `owner/name`. A gitlab `repo.name` is the project's full path, two or more parts (`group/sub/project`), each of letters, digits, `.`, `_` and `-`, starting with neither `-` nor `.` and ending in neither `.git` nor `.atom`. Two settings are for a gitlab repo only, and refused on any other: `host`, a bare lower-case host name (no scheme, port, path or user; `gitlab.com` when left out), and `pipelines`, one of `on_pass` (the default), `skip`, `run` or `gate` ([Pipelines on GitLab](#pipelines-on-gitlab)). Two settings are for a lane with `pipelines: gate` only, and refused on any other: `budgets.pipeline_minutes`, how long the gate waits for a pipeline (1 to 240, 30 when left out), and `pipeline_log`, how much of a failed job's log may cross to the worker: `lines` (1 to 2,000, default 200), `job_kb` (1 to 64, default 16) and `total_kb` (1 to 256, default 64). For example `repo: {forge: gitlab, host: gitlab.example.com, name: group/sub/project, base: main}`. A joint lane's GitLab inputs must all be on one host. `review.max_added_lines` is a whole number from 1 up, and `review` takes no other key; a joint lane, which opens no pull request, takes no `review`. `images.dev`, `images.run` and `lock` are held to a stricter rule: a plain relative path to a file inside the repository, with no empty part, no `.` or `..` part and no trailing slash. A package host is a lower-case DNS name with no scheme, port, path or wildcard, and not the model's own host: the credential's provider opens that already, and `airlock check` refuses it. A credential names a `file` or a `command`, never both. The file holds the secret. A command is a list, a program and then its arguments, run with no shell (write `[sh, -c, "..."]` for a pipe); what it prints on standard output is the secret, for example `command: [security, find-generic-password, -s, airlock-claude, -w]` for the macOS Keychain or `command: [pass, show, airlock/api-key]`. The program is a name looked up on `PATH`, or an absolute path. Either way the secret is read afresh each time a worker sandbox is started and at no other time, with white space at either end removed; it goes to an OpenShell provider and nowhere else, and is redacted from a worker's output and scanned for in its commits just as one from a file is. A command runs with no input, for at most 60 seconds. One that cannot be started, exits non-zero, prints nothing, prints what is not UTF-8 text or runs past 60 seconds stops the run as `misconfigured`; the message names the program and the exit status, never a word the command printed on either stream. `airlock check` never runs the command, since it may ask for a passphrase or unlock a store: it only says when the program cannot be found. The spec folder's and `feedback`'s guards against a credential file have no file to look for when the secret comes from a command. A lane file names the file or the command, never the secret. `airlock check` adds a note when a credential file can be read or changed by anyone but its owner, naming its mode and `chmod 600`; it asks the file's permissions, never its contents.

A commit that adds, changes, removes or moves anything under `.github/workflows/` or `.github/actions/` (local actions are workflow code), compared with the base commit, is not taken and not pushed: the forge would run it outside any sandbox. So is a commit whose tip has a link or a submodule at `.github`, `.github/workflows` or `.github/actions`, which would have GitHub read workflows from somewhere else. Workflows and actions the base branch already holds, left alone, are not a reason to refuse. The worker is told and can commit again without the change. `allow_workflows: true` on the lane's `repo` turns all of this off; `airlock check` then notes it when Actions is on for the repo.

On a GitLab lane the same holds for the project's CI configuration, worked out once from the base commit when the run is prepared and kept with it: the configuration file the project's settings name (`ci_config_path`; `.gitlab-ci.yml` when the setting is empty), `.gitlab-ci.yml` at the top always, and every file they bring in with `include: local:` or a job's `trigger: include:`, followed ten deep. An include written as a glob, or holding a variable (`$NAME`), guards its folder up to the first `*` or `$` (everything, when that is at the top); one with a `..` part, or a file at the depth limit that includes more, guards everything; a configuration that cannot be parsed guards itself and the folder of every `local:` a plain search finds. An include from another project, a template, a component or an address is not in the repository and is not checked; nor is a configuration path in the settings that names another project (`@`) or an address. A link or a submodule at a guarded path or a folder above it is refused as on GitHub. Project settings that cannot be read, or that do not say where the configuration lives, stop the run (`forge_unreachable`) rather than guess. With `allow_workflows: true` none of this is asked or checked.

What this does not stop: workflows already on the base branch still run when the ticket branch is pushed or its pull request opened, and they run the worker's build and test scripts on GitHub's runners with whatever that repository gives such runs, its secrets included. airlock does not stop that, and `airlock check` says so for every GitHub lane whose repository has Actions on (or where that cannot be asked), whatever `allow_workflows` says: the branch is pushed at every `collect`, before the hidden tests have judged anything. The owner's protection is to keep Actions off for the repository, or to give pull-request workflows no secrets. Nor are other files that GitHub or a person's tools read checked: `.github/dependabot.yml` and `CODEOWNERS` among them (GitHub reads both from the base branch, so a worker's copy matters little), and editor or agent settings such as `.vscode/` or `.claude/` in the repo.

**A lane's images.** `images.dev` is the image the worker sandbox and the build sandbox start from; `images.run` is the test sandbox's. Each is a definition file in the repository that begins `ARG AIRLOCK_BASE` and `FROM ${AIRLOCK_BASE}` and has no other `FROM`; a here-document (`<<`) is refused, since the check cannot read one. The host reads both from the base branch, never from a ticket's branch, and builds each with no build context, so a definition cannot copy files from the repository. `prepare` records the names for the ledger, but `implement` and `validate` work them out again each time from the base commit in the run's clone, so a resumed run uses the image that is right now, and one that is no longer built stops it with a line saying to run `airlock images`. An image is named `airlock-layer:` and a hash of its definition, the base image's id and the harness; when any of the three changes it must be built again. After building, the harness inside the image is compared with this checkout's, and an image that changed it is removed. `ENV` lines in a definition do not reach commands run in a sandbox (measured 7 December 2026): programs must be on the default path, and anything else is set by the command itself. `packages` opens the named hosts to the worker sandbox and the build sandbox for `GET` and `HEAD` only, to every program in them; the test sandbox has no network whatever the lane says.

#### Leaving no trace of the tool

`footprint` is for a product that must show no sign of airlock in its repository, branches, commits or pull requests, for example while a team tries it. Each key can be set alone; with none set, or no `footprint`, nothing changes. A joint lane takes no `footprint`.

- `images: host`: `images.dev` and `images.run` are files on the host, relative to the lane file (any path, absolute too), read there by `airlock images`, `check` and every stage, never from the repository or the forge. `airlock check` refuses one inside the lane's spec, hidden-tests or tickets folder. The worker is not told of them and cannot propose a change to them; the body has no line about a changed definition. The ledger's `lane_images`, from `prepare`, is then the only record of which images built a run.
- `base_arg`: the build argument a definition begins with, in place of `AIRLOCK_BASE`: `A-Z` first, then `A-Z`, `0-9` and `_`, at most 64 characters. A definition must then begin `ARG NAME` and `FROM ${NAME}`, and one that begins `ARG AIRLOCK_BASE` is refused.
- `branch`: the ticket's branch name, from `{ticket}` (the ticket's id), `{counter}` (the run's number for that ticket, counted over every run of it in the ledger) and `{run}` (the run id). It must hold `{run}`, or both `{ticket}` and `{counter}`, so two runs never get one name, and names nothing else. `airlock check` tries it with every ticket's id and refuses a name `git check-ref-format --branch` refuses, or the lane's base branch. `prepare` records the branch, so a resumed run keeps it, and the rule that holds the next ticket while a pull request is open asks for the branch each run recorded. Without it the branch is `ticket/<run id>`.
- `body: plain`: the pull request body with no word of the tool (see [Feedback on a run](#feedback-on-a-run) for the usual one): the ticket's body; `Acceptance: passed (N of N).`, or on a draft `Acceptance: not passing (M of N met).` (`Acceptance: not tested.` when no attempt was), where N counts the gate's criteria, with no criterion id, table or count of checks; the pipeline, iterations, time and cost, and specification lines as usual; `## Feedback`, each round as `Round N.` and the owner's words; `## Why this needs a person`, with how the run ended in words that name neither the tool nor the worker and `Attempts tested: N.` in place of the counts of failing checks; `## For the reviewer`; the worker's summary, quoted line by line, under `## Notes from the author`; and no closing line. A handed-back draft is titled `Draft: <id>: <title>` (GitLab reads that prefix as a draft, and never gets it twice); a passed run's title is `<id>: <title>` as usual. The full verdict table stays on the host, in `airlock report`.
- `words`: up to 50 plain strings, each 2 to 64 characters, matched in any letter case; `criteria: true` adds every criterion id in the hidden tests' manifest, matched as a whole word (the characters either side are not ASCII letters, digits or `_`, so `AC-1` is not found in `AC-10`). They are never regular expressions. `collect` refuses a commit when a word is in a new commit's message, in a path the branch adds, or in a line the branch adds, compared with the base commit, read in the host's clone by `git diff` with no diff driver, `textconv` or external diff and at most 16 MB of it; a binary file is checked by its path only. In a commit, `criteria` refuses only the ticket's own gate ids, the ones the worker is told: a refusal names the word, and must not tell a worker an id it was never given. A branch made from `branch` that the forge already has is stepped past: the counter goes up until the name is free. The worker is told the word and where (see [What may cross to a worker](#what-may-cross-to-a-worker)) and can commit again; the ledger has `repo_refused` with `the commit holds a word the lane refuses`. A diff or message that cannot be read refuses the commit too: the check is never skipped. With either set, the worker's brief ends with one fixed sentence, `Do not name the tools used to run this work, or the acceptance criteria's ids, in anything you commit.`, and never with the list; and the same list is taken out of the worker's summary before any body is written, each match replaced with `[removed]`, with a `summary_redacted` event in the ledger giving how many, never which.

Other things that reach the forge: commits carry the lane's `commit` name and email, which the owner sets; on GitLab `ci.skip` is a push option, not text in the repository; calls to the forge go through `gh` and `glab`, which send their own user agents, not airlock's. airlock adds no label, trailer or note to a commit or pull request beyond the body and title above.

`web_search` (default `true`) lets a lane's workers use Claude Code's web search. It runs on the model provider's side, inside the call to the model, so it needs no way out of the sandbox, and each search costs a cent on top of the tokens. With it on, a worker can put what it can read, the repo and the spec, into search queries: an accepted risk, which `airlock check` notes for every lane that can reach a model. The hidden tests and the credential are never in a worker's sandbox. Web fetch is off for every worker: it would fetch from inside the sandbox, which can reach only the model's host. Both are flags on the command the engine starts, so they stop an accident, a well-behaved Claude Code, and not a hostile worker that starts a Claude Code of its own: what stands against that is the provider's list of allowed paths and, with the meter, its check of each request's body.

`cap` says who holds the hard cap on a ticket's spend. `engine`, the default: the engine's own count, which misses a second program in the sandbox that calls the model and reports nothing, for at most one stage's time limit. `meter`: the spend meter at the gateway (`docs/meter.md`), which counts every call; the ticket is refused there at `hard_usd`, and the engine still stops it in an orderly way at `ticket_usd`. On a `meter` lane `run` and `resume` ask the meter first and start nothing while it is down or its daily limit is reached, and `resume` starts nothing while the meter has stopped the run (`reply_not_countable` or `meter_fault`; see `docs/meter.md`). A run names itself to the meter by a key made of a random part, made when the run first runs on a `meter` lane and kept in its `run_started` event as `meter_key`, and the run id: a project made again counts its run ids from 1 again, and the meter keeps its totals. While a worker runs, a meter that does not answer two ticks in a row (its heartbeat or its total) stops the worker as `meter_unreachable`; one tick without an answer is let pass. If only the last ask, when the worker has finished, goes unanswered, the stage is kept with its signal, its `cost_usd` is the larger of its own figure and the meter's last, and its output holds `meter_total: "unknown"` to say that figure is not the meter's final one; the run goes on, and the next ask of the meter (naming the next worker sandbox, the next worker stage's first total, or `resume`'s first ask) stops it as `meter_unreachable` if the meter is still quiet, with the work kept. Each worker stage's meter figure is counted from where the previous worker stage's ended, not from the stage's own start, so what the meter books for the run between two stages (a helper left running in a kept sandbox, a reply still in flight) is in the next stage's `cost_usd`; a resume carries the meter's total for the run less the ledger's sum of `cost_usd` (nothing, when the ledger's is the larger) into its first worker stage. Nothing is counted twice. `airlock check` reports a `meter` lane whose meter is not answering, and notes every lane's mode in words; `run` and `resume` ask the meter about the lane being run only, so an `engine` lane runs whatever the meter is doing. A `meter` lane's worker policy also tells the meter the lane's `web_search`: with it off, a request that asks for web search is refused at the gateway, whatever started it in the sandbox.

#### The base image

Every sandbox, the worker's, the build's and the test's, starts from the base image, unless the lane names `images` of its own, which are built on top of it. With a lane file, the base image is the file's top-level `base_image`, else `airlock-base:dev`; the `AIRLOCK_IMAGE` environment variable is never read. Only the `airlock-sandbox` commands, which have no lane file (`build-image` with no `--name`, `validate`, `worker`), go by `AIRLOCK_IMAGE`, else `airlock-base:dev`. So an image built with `AIRLOCK_IMAGE` set and no `--name` is one the engine will not look for: name it in the lane file's `base_image`, or build with `--name`. `base_image` is `name:tag` or `name:tag@sha256:<digest>`, with an optional registry host and port in front, such as `registry.example.com/owner/airlock-base:1`; anything else is refused when the lane file is loaded. It is handed to each thing that uses the base, and nothing is kept for the process, so a second lane file loaded beside it has its own. Once it is set, every use of the base goes by it: the image check in `airlock check`, `run` and `resume`, the layer builds and their names, the worker, build and test sandboxes, and the image that `prepare` and `gather` record. The lane file is the host's, so `base_image` is never read from a worker's branch.

airlock never pulls an image. If the base image is not on the machine, or is labelled with another harness, `check` says so, names the image, and says to build it with `airlock-sandbox build-image --name NAME` or to pull the copy built from this checkout and check it with `airlock-sandbox check-image NAME`. Checked on Docker 29: after `docker pull name:tag@sha256:<digest>`, Docker answers for `name:tag@sha256:<digest>` and not for the bare `name:tag`, so write `base_image` exactly as it was pulled. Checked on Docker 29 too: an image pulled that way has no tags, only a digest, so a layer build that fails its check removes the image it built only when it has neither, and never a base pulled by digest (`test_a_failed_check_removes_nothing_when_the_image_has_no_tag_but_was_pulled_by_digest`). Not checked: whether OpenShell starts a sandbox from a name in the digest form; `name:tag` is the form every sandbox test here uses.

A model id with a bracket suffix, such as `claude-sonnet-5-5[1m]`, must be quoted in a lane file (`model: "claude-sonnet-5-5[1m]"`): left bare, YAML reads `[1m]` as a list.

### Pipelines on GitLab

Every push to a GitLab lane carries the push option `ci.skip` unless `pipelines: run`, so no pipeline runs while a worker iterates. GitLab keeps a record with status `skipped` for each such push, and a second one when the branch already has an open merge request (one for the push, one for the merge request). What else runs depends on the rule:

| `pipelines` | What runs |
|---|---|
| `on_pass` (default) | Opening the merge request starts the project's own merge-request pipeline if its configuration has one, a handed-back draft's too, and that pipeline runs the worker's scripts. On a pass, once the pull request is open and ready, airlock makes sure one pipeline that is not `skipped` exists for the final commit, or says in the pull request why not: it looks for one three times, two seconds apart; if there is none it starts one on the merge request. If GitLab refuses that, it starts one on the branch. If the answer was lost or could not be read, the merge request's may have been made: airlock looks once more, takes it if it is there, starts nothing more if the look fails, and only goes on to the branch if the look finds none |
| `skip` | Pushes start none and airlock starts none; opening the merge request still starts what the project's configuration starts for one |
| `run` | No `ci.skip`: GitLab's own behaviour, a pipeline at every push with whatever the project gives unprotected branches |
| `gate` | Pushes carry `ci.skip`. At every attempt that meets every criterion, the `pipeline` stage starts the project's pipeline on the ticket's branch and waits for it; a red pipeline sends the worker round again ([The pipeline gate](#the-pipeline-gate)). Opening the merge request still starts what the project's configuration starts for one |

On a pass under `on_pass` the run records a `pipeline` event, and the pull request's body gets one line under the verdict table: `Pipeline: <address>`, `Pipeline: not started (<reason>)`, or, when GitLab could not be asked, `Pipeline: not known (<reason>)`, since opening the merge request may have started one. The address is airlock's own, `https://HOST/PROJECT/-/pipelines/N`, built from the pipeline's number for the lane's host and project, never GitLab's text; a recorded address of any other form is not written, and the line says `not known`. The reason is airlock's own, one of three fixed lines, and nothing GitLab said: "GitLab could not be asked whether one had run", "GitLab would not start one; pipelines may be off for the project, or nothing in its configuration runs for this branch", "GitLab's answer could not be read". When the last look fails, nothing is started, whatever the earlier looks found: a blind start could make a second pipeline. If writing the line fails, the run still passes and the ledger has a `pipeline_line` event. A pipeline never fails a run, and a resumed run does not ask again for a commit its ledger already has a `pipeline` event for. The same holds when feedback that changed nothing leaves a passed pull request ready. A handed-back draft asks for none. GitHub and local lanes start no pipeline and write no such line.

#### The pipeline gate

Under `pipelines: gate` the project's own pipeline is part of the repair loop. The lane's graph must end its build loop on the `pipeline` stage, `until: {pipeline: passed}`, with `filter`'s `not_passed` in `repeat_on`; `airlock check` refuses a `gate` lane whose build loop does not end with `filter` (its `not_passed` in `repeat_on`) then `pipeline`, and a `pipeline` stage on any other lane or outside a loop; the stage itself runs nothing unless `filter` passed in the same iteration. `airlock init` writes such a graph, named `gate`, into the lane file it makes.

When `filter` finds every criterion met, `pipeline` starts a pipeline on the ticket's **branch** for that commit (`POST /projects/:id/pipeline?ref=BRANCH`), records its number in the ledger at once (`pipeline_started`), and asks about it every 30 seconds for at most `pipeline_minutes`. Waiting does not count against `stage_minutes`; it does count in the run's time.

- **Green** (`success`): `passed`, and the loop ends converged. `deliver` writes `Pipeline: <address>` under the verdict table, the address airlock's own, and starts no second pipeline.
- **Red** (`failed`): `failed`. The attempt counts as not passed, uses an iteration and counts against the cost limit like any attempt. The next worker is told, in fixed words, that every criterion was met and the project's pipeline failed, with each failed job's name, stage and log tail ([What may cross to a worker](#what-may-cross-to-a-worker)). The next attempt goes through the hidden tests again before another pipeline is started.
- **Not finished in time, cancelled, skipped, gone, or GitLab could not be asked**: the run stops as `pipeline_unfinished`. It never passes or fails on this. `airlock resume` asks again about the pipeline the ledger recorded, and starts a new one only when GitLab no longer has it.
- **No pipeline for the branch**: when GitLab gives its plain no (`400`) to starting one, because the project's rules start nothing for a branch, the run stops as `misconfigured`: "the project's pipeline does not run for the ticket's branch; gate needs one that does".

airlock never retries a job or a pipeline: a red pipeline is red, and a flaky job is the owner's to retry, then `airlock resume`, or to answer with `airlock feedback`. A run handed back whose last tested attempt had a red pipeline says so in `## Why this needs a person`: `The last pipeline failed: <address>.`

The failed jobs are listed with `GET /projects/:id/pipelines/:n/jobs?scope[]=failed`, page by page, at most 1,000 (more stops the run as `pipeline_unfinished`); a refused login, permission or rate limit (`401`, `403`, `429`) is GitLab that could not be asked; for each, only its number, name and stage are kept. Each log is read through `GET /projects/:id/jobs/:job/trace` as bytes, only its last `job_kb` and 4 KB more kept. No artifact is ever fetched: an artifact is a file the worker's code made on a runner, and the host never handles, unpacks or runs what a worker made.

A known limit of this first version: a branch pipeline skips jobs a project keeps for merge requests only (`rules: if: $CI_PIPELINE_SOURCE == "merge_request_event"`), such as a changelog check or a secret scan over the merge request's commits. `gate` can then go green and the merge request's own pipeline go red after delivery, which airlock does not read. A `gate` project should run those jobs on branch pipelines too. GitHub, with check runs in place of a pipeline, is not covered.

What this does not cover: a pipeline a person starts runs the worker's build and test scripts too; airlock guards the CI configuration files, not the scripts they call; and a configuration brought in from another project or an address is not checked. Measured on gitlab.com in December 2026. On 9 December 2026 the toy ticket passed there (`engine/tests/test_real_gitlab_toy.py`), and a handed-back draft and `airlock feedback` ran for real on the same merge request: the draft prefix went on, then came off, and airlock started exactly one merge-request pipeline for the final commit, whose address was in the body. A pipeline whose jobs really execute, an older GitLab and a self-hosted instance have not been tried.

### A joint lane

```yaml
lanes:
  together:
    inputs:
      first:  {repo: {forge: github, name: owner/first, base: main}, build: {command: "sh build.sh", built_dir: out},
               images: {dev: images/dev.Dockerfile, run: images/run.Dockerfile}, packages: [packages.example]}
      second: {repo: {forge: github, name: owner/second, base: main}, build: {command: "sh build.sh", built_dir: out}}
    run_on:       first        # optional: the input whose run image the test sandbox starts from
    holdouts:     together     # hidden tests whose entry points begin with an input's name: first/bin/tool
    test_minutes: 30           # optional: the time limit of each input's build, and of the tests
```

A lane with `inputs` in place of `repo` is a joint lane. It has no worker, no tickets, no credential and no graph of its own. `airlock run --lane NAME` runs it once: `gather` clones each input at its base branch, `assemble` builds each in a build sandbox of its own (on that input's dev image, with its package hosts) and unpacks each built folder at `/sandbox/built/<input>` in one test sandbox with no network, and `verdict` reads each criterion of the hidden tests as met or not met. The run passes when every criterion is met, fails when one is not or an input does not build, and stops for a person when the tests could not judge one. A run is named after the lane (`together-1`). It is not resumed: run the lane again. The hidden tests' `entry_points` begin with an input's name. In the test sandbox the programs under test can read every input's built folder, since they are tested together, and can write none of them: pair only repositories you would trust to read each other's output.

A joint lane's name is 1 to 64 characters from `A-Z a-z 0-9 . _ -`, as a ticket's is, since it names the run and its folder. An input's name is lower-case letters, digits, `-` and `_`, at most 32 characters; every input is on the same kind of forge; `run_on` must name an input that has `images` (without it, the test sandbox starts from the airlock base). An input that names `images` names both, and both must be built before the lane runs, though only the `run_on` input's run image is used: the others' run images are built for nothing. `test_minutes` is also the time limit of each input's build in `assemble`. A lane file may hold joint lanes only, and then needs no `graphs`. `airlock images --lane NAME` builds the dev and run image of every input that names them, and `airlock check` checks each input's images as it does a ticket lane's, and that each of the hidden tests' entry points begins with an input's name. A lane with `inputs` takes no ticket-lane setting (`repo`, `tickets`, `graph` and the rest); one that has any is refused, naming them.

### An agreement lane

```yaml
lanes:
  agree-tests:
    agree:
      spec:    spec                        # the same host folder a build worker is given
      cases:   agree/cases                 # a folder of chunks; each chunk a folder of cases; on the host only
      answers: agree/answers               # where agreed answers and reports are written; on the host only
      format:  agree/answer.schema.json    # the shape of one answer, as JSON Schema (2020-12)
      readers: [{model: claude-sonnet-5-5}, {model: claude-opus-5-5}]   # two or more
    credential: {kind: subscription, file: ~/.config/airlock/claude-token}
    budgets:    {ticket_usd: 2.00, stage_minutes: 30}   # cap: meter and hard_usd work as on a ticket lane
```

A lane with `agree` works out the expected results that hidden tests will check. It has no repository, no tickets, no hidden tests and no graph of its own, and it takes only `agree`, `credential` and `budgets`; a lane that has any other setting is refused, naming it. Its name is 1 to 64 characters from `A-Z a-z 0-9 . _ -`.

**Chunks and cases.** A chunk is a folder directly in `cases` (a hidden folder, such as a checkout's `.git`, is not one). A case is one regular file directly in a chunk, named by the same rule as the lane, of at most 64 KB; a chunk holds 1 to 1,000. The file's name is the case's id. A case that needs several inputs, such as a program's arguments and what a program it calls answers, is bundled by the project into its one file, in any form; the toy's are JSON (`examples/toy/agree/cases/chunk-01/rate-plain.json`):

```json
{"args": ["--from", "USD", "--to", "EUR", "10"], "rates_command": {"stdout": "1.17\n", "exit": 0}}
```

`airlock run --lane NAME` takes the first chunk, in name order, with no passed run; `airlock run --lane NAME CHUNK` takes that one, also one that has passed, for example after a fix to the spec. The run id is `<chunk>-<n>`.

**The run.** Each reader in turn is a worker stage of its own, `read-1`, `read-2` and on, then `compare`. A reader starts in a fresh sandbox from the lane file's base image, with the worker policy (the model's host only, no package host) and the lane's credential, holding `/sandbox/spec`, `/sandbox/cases`, `/sandbox/answer.schema.json` and an empty `/sandbox/answers`: no repository and nothing else. Claude Code runs with web search and web fetch off, whatever any lane says, and `--max-turns` 60 and two for each case. It is told, in fixed words, to write one answer for each case to `/sandbox/answers/<case id>.json` from the specification alone. Each answer comes out on its own through a 64 KB limit and is kept on the host as bytes: a file that is not there, is a link or is not a regular file is `missing`, a larger one `too_large`. The cost limit is checked before each reader and counts every reader in every round.

**An answer** is any JSON value that fits the format, or `{"undecided": "<one paragraph, 1 to 2,000 characters>"}` when the reader finds that the specification does not decide the case. `compare` runs on the host and runs nothing a reader wrote. An answer is parsed strictly (UTF-8, no repeated key, no `NaN` or `Infinity`), then checked against the format by `jsonschema` in a child process, with no format assertions and no reference ever fetched; a check that runs past 2 seconds, such as a `pattern` built to backtrack, is cut off. An answer that fails gives that case, for that reader, one of `missing`, `too_large`, `not_json`, `not_in_format`, `format_check_ran_over` or `format_check_failed`. Two answers agree when they are equal as JSON values: key order and spacing do not matter, and every number is compared exactly by its decimal value, so `1` equals `1.0` and `true` never equals `1`. An `undecided` answer agrees with nothing.

**What is written.** Every case agreed across every reader: the run passes, and `answers/<chunk>/<run id>/agreed.json` holds `chunk`, `run`, `round`, `spec_hash`, `spec_commit` (as a worker stage records them), `chunk_hash`, `format_hash`, `models` and `answers` (each case's value, by id, every number exactly as the reader wrote it). `answers/<chunk>/latest` is a text file holding that run id. Otherwise the run fails with `not_agreed`, is handed back, and `answers/<chunk>/<run id>/disagreements-<round>.json` holds the same record with `cases`, `undecided` and `disagreed`: each case that did not agree, with each reader's number, model and its `answer`, its `undecided` paragraph, or why it was `refused`. No file is ever written over, and an answers folder for the run that already holds `agreed.json` stops the run as `misconfigured`. Readers in one round given different specs, cases or formats (the owner changed them mid-round) stop the run as `misconfigured`, and nothing is written. Nothing reaches a forge.

**Rounds.** `airlock feedback RUN FILE` on a handed-back agreement run keeps the file in the run's folder and its hash in the ledger, as for a ticket lane, and starts a new round: fresh readers on the specification as it now is, for every case, each told in fixed words that the specification may have changed. The feedback is never given to a reader, and neither is which cases disagreed. Refused: a run that passed (name its chunk to agree it again), one that stopped or failed another way (run its chunk again), one whose cost limit is spent. An agreement run is not resumed: run its chunk again.

**Seen on the host.** `status` and `report` show `agreement: chunk C, round N: X cases, D disagreed, U undecided`, with the path of the answers or the report, and `list` each chunk and its latest run. While a run goes, `status` names its stage as `read-2 (reader 2 of 2), round 1`. A fault's detail names no case. The ledger holds counts, hashes and paths only: never a case's id, input or answer.

**`airlock check`** refuses `cases`, `answers` or `format` inside, or holding, hidden tests, a tickets folder or the lane file's `.airlock` folder, or inside a git checkout whose remote is a repository a lane names; a spec folder (any lane's) inside, or holding, them; a chunk that breaks the rules above; a format that is not JSON, not a valid JSON Schema, over 1 MB, or has a `$ref` that does not start with `#`; a reader's model with no price; and, with `cap: meter`, a meter that does not answer. It notes the readers and their models, and two readers on one model: they can share a misreading, so give each a different model where the account has them.

### A ticket

A Markdown file in the lane's tickets folder: a header between two lines of `---` with `id`, `title` and `gate` (the criteria it must meet, each named once), then a body that is given to the worker as written. Ids are unique in a folder, and every gate criterion must have hidden tests. The next ticket is the first file, in name order, with no run of that lane in the ledger. A run id is the ticket id and a counter (`T-001-1`); its branch is `ticket/<run id>`.

### A graph

A list of these parts:

- `{stage: NAME, ...settings, repeat_on: [...], stop_on: [...]}`. A signal in `stop_on` ends the run as stopped. In a loop, a signal in `repeat_on` ends the iteration there.
- `{loop: NAME, max: N or a budget's name, body: [stages], until: {STAGE: SIGNAL}}`. It ends `converged`, `exhausted`, or `stuck` when `collect` gave `no_commit` in two iterations running (a commit refused for changing CI workflows does not count), without using the iterations left. The first `no_commit` sends the worker round once more with "no new commit was found". The count is read from the run's recorded signals, so a resumed run counts the same way.
- `{choice: LOOP, converged: [...], exhausted: [...], stuck: [...]}`. `stuck` may be left out: a loop that ends stuck then takes `exhausted`.
- `{fail: REASON}` ends the run as failed.

| Stage | Signals (the first continues) | Settings |
|---|---|---|
| `intake` | `accepted`, `refused` | |
| `prepare` | `ready` | |
| `implement` | `done`, `timeout` (both continue) | `model`, `max_turns`, `session` (`continue` or `fresh`), `fresh_after`, `program` |
| `collect` | `new_commit`, `no_commit` | |
| `validate` | `scored`, `build_failed` | |
| `filter` | `passed`, `not_passed`, `untestable` | |
| `pipeline` | `passed`, `failed` | |
| `deliver` | `delivered` | |
| `hand_back` | `handed_back`, `nothing` (both continue) | |
| `gather` | `gathered` | |
| `assemble` | `scored`, `build_failed` | |
| `verdict` | `passed`, `not_passed`, `untestable` | |

`airlock check` refuses `hand_back` anywhere but a choice's `exhausted` or `stuck` branch, and `deliver` in either of those branches. `pipeline` is for a `pipelines: gate` lane's build loop only ([The pipeline gate](#the-pipeline-gate)).

`gather`, `assemble` and `verdict` are the stages of a joint lane's fixed graph (see "A joint lane"); `airlock check` refuses a lane's graph that names one.

The pull request `deliver` opens has the ticket's body, the verdict table, the cost, which specification the last worker stage was handed (`Specification: commit <12 hex> (sha256:<12 hex>).` when the spec folder is in a git checkout whose `git --no-optional-locks status --porcelain --ignored -- .` in that folder prints nothing, so that a file git ignores counts as a difference, else `Specification: sha256:<12 hex> (not a clean git checkout).`; the hash is over every file's relative path and bytes, in sorted order, and a worker stage records it as `spec_hash` and the commit as `spec_commit`) and the worker's summary, quoted line by line under a heading that says it is the worker's own words, not checked. Under `## For the reviewer`, a section every pull request airlock opens has, it says first how big the change is, as one fixed line: `This change adds A lines and removes R lines in F files.`, with `, B of them binary.` in place of the full stop when git takes B of the files for binary (such a file counts as changed and adds no lines). The counts are from `git diff --numstat --no-renames` between the run's base commit and the commit the body describes, in the run's clone, with no diff driver, `textconv` or hook run; after feedback they are counted again from the run's base commit, not from the round before. The lock file and the image definitions are counted like any file. When git fails or runs past its time limit, the line is `The size of this change could not be counted.`, and the run goes on. On a lane that sets `review: {max_added_lines: N}`, a change that adds more than N lines gets ` This is over the lane's review size of N added lines.` at the end of that line. It is a note for the owner, to split the tickets not yet run: it never fails or stops a run, and neither the size nor the review size is told to a worker. The section then says, in fixed words, when the commit changes the lane's dev or run image definition, and, on a lane that names a `lock` file, whether that file changed and by how many lines. Of a scorecard, only the verdicts and the counts of the last tested attempt are in it: beside each criterion that is not met, `not met (F of N checks fail)`.

`hand_back` is for a loop that ended `exhausted` or `stuck`. It pushes the ticket's branch at the last commit that was collected and opens a **draft** pull request titled `[not passing] <ticket id>: <title>` (an open one for the branch is reused, its title and body written anew); with no collected commit it opens nothing and gives `nothing`. The run still ends as its branch's `fail` says. The body has the same parts as `deliver`'s, from the last tested attempt (with no tested attempt it has no verdict table), the last worker's summary, and a section `## Why this needs a person`: `This run did not pass: ` and `every attempt was used.` or `the worker made no new commit twice running.`; then `Checks failing after each tested attempt: 6, 5, 4.`; and, when the count fell at least once and then either the run ended stuck or the last count is the same as the one before, a fixed note that the specification is often unclear at the criteria that still stand; when it fell and then the last count rose, `The count fell and then rose: the last change undid some of what had been gained.` instead; a count still falling when every attempt was used gets no note. When the branch's commit was collected after the last tested attempt, it ends `The commit on the branch did not build` (or `was not tested`) `: the table and the counts above are for an earlier commit, the last that was tested.` With no tested attempt it says `No attempt was tested: no commit that was collected built.` and gives no trend. A recorded `filter` output that cannot be read is a `misconfigured` fault in `deliver` and `hand_back`, as in `implement`. A handed-back run whose pull request is still open holds the lane's next ticket back, as a passed one does.

### Feedback on a run

`airlock feedback RUN FILE` gives a run of a ticket lane that ended with a pull request the owner's answer, and the same run carries on: the same ticket, run id, branch and pull request. The file is the owner's words: a regular file of UTF-8 text, not empty, at most 16,000 bytes (no more than that and one byte is read), with no control character but newline and tab; a Windows line ending (`\r\n`) is taken as a newline, and a carriage return anywhere else is refused. A file inside the lane file's `.airlock` folder, any lane's hidden tests, a tickets folder or a credential file's folder is refused, asked of the file system as the spec folder's checks are: it would cross whole. They are trusted as a ticket's body is; the text is kept in the run's folder, exactly the bytes whose hash is in the ledger, and a round is not resumed if the kept text has changed. The `feedback` event itself reopens the run: if the command is cut short before the round has started, the run shows as interrupted and `airlock resume` carries the round on. Refused, with a reason and nothing changed: a run still going; one stopped or cut short (resume it first); one that ended any other way (no pull request to carry on); a joint lane's; one whose pull request is merged, closed or cannot be asked about; one whose branch on the forge is not at the commit airlock last pushed ("the branch has commits airlock did not make"); one whose ticket's cost limit is already spent (raising `ticket_usd` in the lane file allows it, since the lane file is read afresh).

Feedback opens a new round: the first is round 1 and each feedback adds one. A round allows the lane's `iterations` again, numbered on from the last (a run that used 5 goes on at 6); the ticket's cost limit and the meter's cap count across all rounds; the count of no-commits running starts again. Every worker stage of a later round gets the repair prompt with every round's feedback and what crossed before (the last verdict with its counts, or the build failure, or no commit; "Nothing is known about the last attempt." when there is none). A round ends through the lane's graph: `deliver` makes the pull request ready under its plain title, `hand_back` makes it a draft titled `[not passing] ...`; both write the body anew with a section `## Feedback from the owner` holding each round's text under `### Round N`, and `hand_back` gives `Checks failing after each tested attempt in round N: ...` for each round (`No attempt was tested in round N.` for a round with none), with its note on the latest round's counts. Iterations, time and cost in the body are the run's totals. A round stopped by a fault is carried on with `airlock resume`.

A run that a fault fails (`budget_spent`, `over_budget`: a fault whose response is `fail`), in any round, on a lane whose graph has a `hand_back` stage, is handed back by that stage before it ends: a draft, `[not passing]`, with `This run did not pass: ` and fixed words for the fault's kind (`the ticket's cost limit was reached.`, `a worker was stopped for spending past its limit.`), never the fault's own detail. With no collected commit it opens nothing. The run still ends failed with the fault's reason, and like any handed-back run it can be given feedback and holds its lane. If the hand-back itself fails (the forge does not answer), its fault is recorded and the run ends as the fault said, with no pull request brought in line.

When a round after feedback collects no commit and the last tested commit passed, `hand_back` leaves the pull request ready under its plain title and writes the body with the passing table, the feedback, and `The worker made no change in answer to the feedback: the branch is still at the commit that passed.` The run's result is still the graph's.

airlock owns the title and body of the pull requests it opens: whenever `deliver` or `hand_back` finds the branch's open pull request, they are written anew and its draft state set, so edits made to them by hand are lost; comments and reviews are not touched. A pull request that is closed or merged while a round runs is not reopened: at the round's end `deliver` or `hand_back` finds no open one for the branch and opens a new one. `status`, `report` and `list` show the round (`status` counts the iteration within the round's allowance: `iteration 2 of 4 in round 2`); a run in a later round that is going or stopped holds its lane while its pull request is open; the watch view shows `feedback given: round N`.

`program` is the worker's command, by default `["claude"]`. Anything put there is run in the worker sandbox with Claude Code's arguments and must print what Claude Code prints in streaming JSON mode. A signal that is neither continuing nor named in `repeat_on` or `stop_on` stops the run outside a loop.

### Run notifications

A lane file can name one program to be told of each run: a run started, each attempt, each run ended, and each refusal by `run`, `resume` or `feedback` before anything starts. airlock hands it a fixed summary as JSON and knows nothing of chat tools, trackers or dashboards: the program does its own sending.

```yaml
notify: {command: [notify/hook], events: [run_started, attempt, run_ended, run_refused, agreement_handed_back]}
```

`notify` is at the top level, beside `base_image`, and serves every lane in the file: each event names its `lane`. `command` is a program and then its arguments, run with no shell. A program written with a `/` is found from the lane file's folder (or as given, when absolute); a bare name is looked up on `PATH`. `events` defaults to all five. Naming a receiver does not change a lane's graph hash (`test_naming_a_receiver_does_not_change_a_lanes_graph_hash`).

**What it is given.** One JSON object on standard input, then end of file. `engine/src/airlock_engine/view.py` names every field, and nothing else is copied through (`test_each_kind_of_notification_holds_exactly_its_named_fields`). Every event has `schema` (`1`: added fields keep it, a changed meaning raises it), `kind`, `run_id`, `at` (UTC), `ticket`, `lane` and `title` (the ticket's title, cut to 120 characters, control characters out; `null` on a joint lane, which has no ticket). All but `run_refused` also have `seq`, the ledger number of the event that caused it, and `round`.

| Kind | Sent after | Its own fields |
|---|---|---|
| `run_started` | the `run_started` event: a first start, a resume, a new round | `resumed` |
| `attempt` | `filter` finishing (`outcome: tested`), a build that failed at `validate` or `assemble` (`build_failed`), `collect` finding no commit (`no_commit`), or the pipeline gate finding the project's pipeline failed (`pipeline_red`) | `iteration`, `outcome`, and when tested `criteria_met`, `criteria_total` and `failing_all` (otherwise `null`): the counts a worker already sees |
| `run_ended` | `graph_result` | `result` (`passed`, `failed`, `stopped`); `reason`, a code (below), with `stage` and `signal`, or `fail`, beside it (otherwise `null`); `pull_request` (`{url, draft}`) or `null`; `pipeline` (an address the lane's forge vouches for) or `null`; `iterations`, `rounds`, `wall_s`, `cost_usd` |
| `agreement_handed_back` | an agreement run's `compare` finishing with `not_agreed` | `cases`, `disagreed`, `undecided`: counts only, never a case, an answer or the report's path (`test_a_handed_back_comparison_sends_the_run_s_counts_and_nothing_else`); `title` is `null` |
| `run_refused` | a refusal before anything started; there is no ledger event | `command` (`run`, `resume` or `feedback`), `reason` (a code, below), `held_by` (the run whose pull request holds the lane, for `lane_held`), `problems` (how many, for `lane_file`). `run_id`, `ticket` and `title` when known |

Never sent: anything of a scorecard but those counts, a build log, a fault's detail, a stage's own reason, the worker's output or summary, the ticket's body, the spec, the owner's feedback (`test_a_notification_holds_no_scorecard_build_log_fault_detail_or_worker_summary`).

**The reason.** `run_ended.reason` is `""` for a pass; a fault's kind from the list under [Faults](#faults) (`other` for any kind not there); `stage_signal`, with the `stage` and `signal` that stopped the run; or `graph`, with `fail`, the `fail` node's reason as the lane file declares it, made plain and cut as a title is. It is read from `graph_result`'s `code`, set where the run ended, and never from `graph_result`'s `reason`, which can hold a fault's detail (`test_a_run_ended_by_a_fault_gives_its_kind_and_never_its_detail`, `test_graph_result_records_a_fixed_code_for_a_pass_a_fault_a_stage_signal_and_a_fail_node`). A run recorded before `code` was kept is sent as `other`, unless it passed: a pass has no reason (`test_an_older_pass_with_no_code_has_no_reason`).

`run_refused.reason` is one of `meter_down`, `meter_unreadable`, `meter_unclear`, `daily_limit`, `meter_stopped_run`, `lane_held`, `no_ticket_waiting`, `no_such_ticket`, `no_such_lane`, `no_such_run`, `lane_file`, `run_ended` (`resume` of a run that has ended), `run_still_going` (`feedback` for a run that has not ended, or `resume` of a run another runner is working on), `joint_lane`, `feedback_missing`, `feedback_unreadable` or `other` (among them: `feedback` when the ticket's cost limit is spent, the pull request is no longer open, or the branch has commits airlock did not make). Every refusal is raised with its code (`test_every_cannot_start_in_control_and_joint_carries_a_code_from_the_list`), and none of its words is sent (`test_a_refusals_own_words_are_never_sent`). A refusal is sent only when the lane file can be read and its receiver passes the check below: otherwise nothing is sent and the refusal is on standard error as it always was (`test_a_lane_file_that_cannot_be_parsed_sends_nothing_and_exits_as_today`).

**Whether a pull request is a draft.** `deliver` and `hand_back` add `draft` to their output: what airlock asked the forge for. A handed-back pull request left ready, after a round that changed nothing on a branch that passed, is not a draft (`test_a_handed_back_pull_request_that_stays_ready_is_sent_as_not_a_draft`).

**How it is run.** Only once the event that caused it is in the ledger (`test_a_run_sends_run_started_attempts_and_run_ended_in_ledger_order_each_after_its_event_is_written`). In the lane file's folder; with only `PATH`, `HOME`, `LANG` and `TZ` of the engine's environment, and no credential (`test_a_receiver_is_given_no_credential_in_its_environment`); its output discarded; for at most 10 seconds, after which its whole process group is killed, so a child it started cannot hold the run either (`test_a_receiver_that_starts_a_child_that_never_ends_does_not_hold_the_run_past_its_limit`). An interrupted run (Ctrl-C, SIGTERM) kills the receiver's group too (`test_a_receiver_interrupted_while_it_runs_is_ended_with_its_group`). A receiver that cannot start, exits non-zero or runs out of time adds a `notify_failed` event and the run goes on as it would have (`test_a_receiver_that_exits_non_zero_hangs_or_cannot_start_adds_notify_failed_and_the_run_ends_as_it_would_have`). For a refusal there is no run to record it in, so it is one line on standard error, `notify: run_refused: exit status N` (or `timed out`, `could not start`), and the exit status is unchanged. Delivery is at least once: a resumed run sends `run_started` again, and `seq` puts events in order and finds repeats (`test_a_resumed_run_sends_run_started_again_with_the_same_run_id_and_a_later_seq`). A run killed outright sends no `run_ended`; its `resume` sends `run_started` with `resumed: true`.

**Never what a worker wrote.** `airlock check` resolves the program and refuses it when it is inside, or is a link into, the lane file's `.airlock` folder (the run records and the host's clone of the worker's branch), a spec folder, hidden tests, a tickets folder or a credential file's folder, or when it is not found. It asks the file system, as the spec folder's checks do, and never runs the program (`test_check_refuses_a_receiver_in_the_airlock_folder_a_spec_folder_hidden_tests_a_tickets_folder_or_a_credentials_folder`, `test_check_refuses_a_receiver_linked_into_any_of_those_folders`, `test_check_never_runs_the_receiver`). `run`, `resume` and `feedback` make the same check before they start, and refuse with `lane_file` (`test_run_refuses_a_receiver_moved_into_the_airlock_folder_after_check`). A run resolves the program once, when it starts, and runs that file for every event, so a link re-pointed during the run is not followed (`test_a_receiver_link_re_pointed_during_a_run_is_not_followed`). A program that is missing is a problem for `check` and `notify --test` only: a run goes on without it, and each event it could not send is a `notify_failed` with `started: false` (`test_a_missing_receiver_never_changes_a_run`). Not covered: a receiver kept in the product's own repository and pulled after a worker's pull request is merged runs what was merged. That is the operator's choice, as with any merged code.

`airlock notify --test --lane NAME [--kind KIND]` sends one made-up event (`run_ended` unless `--kind` says otherwise) with every field a real one has, `test: true` and `run_id: "test"`; prints `exit status N`, `timed out` or `could not start`; exits 0 when the receiver exited 0, else 1, and 2 when the lane file names no receiver, the lane is not there or the receiver is refused. It writes nothing to the ledger (`test_notify_test_sends_one_event_with_every_field_and_writes_nothing_to_the_ledger`).

### Replays

`airlock export [RUN] [--out FILE] [--html]` writes the story of a run that has been recorded, so it can be shown to someone later, away from the host. With `--html` the file is the replay page (`engine/src/airlock_engine/viewer/index.html`) with the run inside it: one file that opens in a browser from disk, needs no server and asks nothing of the network. Without it, the file is the JSON alone. `--out` defaults to the run id with `.json` or `.html`, in the current folder.

**What it holds.** `engine/src/airlock_engine/view.py` names every field (`EXPORT_FIELDS`), and nothing else is copied through (`test_every_item_holds_only_its_named_fields`). The top level has `schema` (`1`: added fields keep it, a changed meaning raises it), `source` (`recorded`), `run`, `graph`, `budgets`, `items` and `totals`.

- `run`: the run id, ticket, the ticket's title and body, lane, forge, the branch the worker worked on, the pull request (`{url, draft}`) and how the run ended (`result`, and a `reason` code as a notification has it, with `stage` and `signal`, or `fail`).
- `graph`: the lane's graph as plain stage names, loops and choices, when it is the graph the run ran (its hash matches); otherwise `null`, and the page draws the path from the items.
- `budgets`: the run's limits as numbers: `iterations`, `ticket_usd`, `hard_usd`, `stage_minutes`, `pipeline_minutes`.
- `items`, in ledger order, each with `kind`, `seq` and `at`: a run or round starting; the owner's feedback, as written; each stage starting and finishing, with its signal, time and cost; the criteria a test stage met, and for each not met how many of its checks fail and how many there are (the counts a worker already sees); a sandbox starting, by role; what the worker did, taken from its trajectory as the live view takes it, each as a tool and one line of at most 80 characters (at most 2,000 for a stage, the first and last thousand); the worker's closing summary; a fault's kind and what was done about it; a pipeline's address and state, and each job's name and stage; the result; and the pull request's size line, counted again from the host's clone.
- `totals`: `wall_s`, `cost_usd`, `iterations`, `rounds`.

**An agreement run** has counts only. Its `run` has `readers` (how many; `null` on any other run); each `read-N` stage's finish has `reader`, `cases`, `taken` and `missing`, and `compare`'s has `cases`, `disagreed` and `undecided`. A reader is handed the cases and writes the answers, so its trajectory and summary are never read for an export, and no case's name, input or answer, no report and no path is in one (`test_no_case_answer_or_reader_s_words_are_in_an_agreement_run_s_export`, `test_an_agreement_run_never_reads_a_reader_s_actions_or_summary_whatever_it_is_given`). The page shows the readers and how many cases agree in place of criteria.

The ticket's body, each feedback and the summary are kept as plain lines, at most 16,000 characters each, with every control character but newline and tab taken out (`test_the_owner_s_text_and_the_worker_s_summary_are_kept_as_plain_lines`). All three are already in the pull request.

**Never in it.** A scenario, a scorecard, a build or harness log, a checker's output, a fault's detail, a stage's own reason, a sandbox's id or a pipeline job's log (`test_nothing_from_the_hidden_tests_logs_faults_or_sandboxes_is_in_an_export`); a pipeline address the lane's forge does not vouch for (`test_a_pipeline_address_the_forge_does_not_vouch_for_is_left_out`), or a pull request address that is not the forge's own for the lane's project (`test_a_pull_request_address_the_forge_does_not_vouch_for_is_left_out`, `test_only_the_forge_s_own_address_for_a_pull_request_of_the_project_is_taken_for_one`); a fault's detail, even when the run ended by it (`test_a_run_ended_by_a_fault_gives_the_fault_s_kind_never_its_detail`).

**Where it is written.** Never over a file, and never inside `.airlock`, the hidden tests, a tickets folder, a spec folder, an agreement lane's cases or answers, or a credential file's folder (`test_export_never_writes_over_a_file_or_among_the_run_records_the_tests_or_the_tickets`, `test_an_export_is_never_written_among_an_agreement_lane_s_cases_or_answers`). It is opened so that it cannot already be there or be a link. Before it is written it is scanned for the lane's credential, as a worker's output is; on a hit nothing is written and the message names none of it (`test_an_export_holding_the_lane_s_credential_is_withheld_and_the_message_names_none_of_it`). A credential that cannot be read to make that scan writes nothing either. The run's own files are left as they were (`test_export_writes_the_run_s_story_as_json_and_changes_nothing_of_the_run`).

**The page.** Plain HTML and JavaScript, with no build step. Its policy loads nothing from anywhere (`test_the_page_says_by_policy_that_it_loads_nothing_from_anywhere`), and in a browser a request made by a script on the page is blocked (`test_the_page_s_policy_blocks_a_request_even_when_a_script_on_it_asks_for_one`); it puts text on the page only as text (`test_the_page_s_script_never_turns_text_into_html_or_code`, and in a browser `test_what_a_worker_wrote_is_shown_as_text_and_never_runs`); it makes a link in one place, and only for a plain `https` address (`test_a_link_is_made_in_one_place_and_only_for_a_plain_https_address`). The run is written into the page with every `<`, `>` and `&` escaped, so nothing in it can end its script element (`test_the_page_s_data_cannot_end_its_script_element`). An export of another schema is refused in plain words (`test_an_export_of_another_schema_is_refused_in_plain_words`). The browser tests are marked `browser` and run only when asked (`uv run pytest -m browser`); they need Playwright's Chromium, or `AIRLOCK_CHROMIUM` naming another, and are skipped, saying why, on a machine with neither.

### What may cross to a worker

The ticket's body and the spec folder; after feedback, every round's feedback as written, in order, under `## Feedback from the ticket's owner` and `### Round N`, with the fixed sentence "The specification may have changed since the last attempt: read it again where the feedback points."; the project contract's brief for the lane (`airlock_engine/contract.py`): its build command, built folder, size cap, package hosts, lock file path and image definition paths as the lane file gives them, and the names and paths of the hidden tests' entry points; each gate criterion's id with `met` or `not met`; for each that is not met, how many of the hidden checks under it fail and how many there are, how many distinct checks fail in all under the gate's criteria (with a fixed sentence that one check can count under more than one criterion), and that total after the tested attempt before, when there was one (whole numbers only: a check is one scenario of the scorecard, counted under each criterion it names and failing when its result is anything but `pass`; no scenario's id, input or output crosses); "no new commit was found"; "the commit was not taken because it changes CI workflows or actions", in fixed words chosen by the kind of forge, never by anything the forge said: on GitHub and local lanes "Your last commit was not taken, because it changes files under `.github/workflows/` or `.github/actions/`. A worker may not change CI workflows or actions. Undo those changes and commit again.", on a GitLab lane "Your last commit was not taken, because it changes the project's CI configuration (`.gitlab-ci.yml`, the project's own configuration file, or a file either includes). A worker may not change CI configuration. Undo those changes and commit again."; on a lane with `footprint` `words` or `criteria`, the fixed sentence above in the brief and, when a commit is refused for a word, "Your last commit was not taken, because PLACE holds "WORD", which may not be committed. Take it out and commit again.", where WORD is the owner's word or a criterion id the worker wrote and PLACE is ``the path `PATH` `` or ``line N of `PATH` `` (`an added file` when the path is not plain text of at most 200 characters with no backtick; a line number past 1,000,000 gives the path alone); for a commit message, "Your last commit was not taken, because a commit message holds "WORD", which may not be in one. Rewrite that commit so its message does not hold it (a commit on top does not change it), and commit again."; or "Your last commit was not taken, because it could not be checked. Commit again."; the name of the branch it works on (`ticket/<run id>`, or the lane's `branch` template filled in, which can tell it how many times the ticket was run before); "the build failed" with the last 16,000 bytes of the build log (only the build sandbox's output is ever written to it), with every control character but newline and tab, and every byte that is not text, taken out; under `pipelines: gate`, after an attempt that met every criterion and whose pipeline failed, the fixed sentence "Every acceptance criterion was met, but the project's own pipeline failed for your last commit. The work is not done until it passes. These jobs failed:", then each failed job's name and stage (one line each, at most 100 characters, control characters and backticks taken out) and the tail of its log: decoded as UTF-8 with replacement; ANSI escapes, GitLab's section markers and every control character but newline and tab taken out; cut to the lane's `pipeline_log` at a line, the first line dropped when the log was read from its middle, with the fixed words "Its log was cut: these are its last lines."; withheld whole, with "Its log is not shown.", when the worker session's redaction (or, with no session open, the lane's credential) would change it; past `total_kb` a job is named only, with "Its log is not shown: the logs above use all the room there is."; a log that could not be read is "Its log could not be read." Each log sits in a code fence longer than any run of backticks in it. Never a log of a job that passed or was skipped, an artifact, or anything else GitLab said. The owner chose this, every failed job's log tail, on 11 December 2026. Nothing else. A reader of an agreement lane is not a worker and never meets one: it is given the specification, one chunk's case inputs, the answer format and the fixed reader prompt, and in a later round one fixed sentence that the specification may have changed ([An agreement lane](#an-agreement-lane)). A conversation's id is kept for `--resume` only in the form Claude Code gives (letters, digits, `.`, `_` and `-`); a command line that would still hold a NUL byte is a `misconfigured` fault and nothing is started. `airlock_engine/crossing.py` is the only module that builds text for a worker.

### The ledger

`ledger.db` is SQLite with two tables, `runs(run_id, ticket, lane, graph_hash, created_at)` and `events(run_id, seq, at, kind, body)`. Events are only ever added; `body` is JSON.

| Event | Body |
|---|---|
| `feedback` | `round` (2, 3 and on), `file` (the text as given, in the run's folder: `feedback-<round>.md`), `hash` (`sha256:` of its bytes), `from_iteration` (the round's first iteration) |
| `run_started` | `ticket`, `lane`, `graph_hash`, `budgets`, `resumed`; `round` in a round after feedback; on a `cap: meter` lane `meter_key` (the run's own part of its key to the meter, the same on every start of the run); on a resume also `swept` (what the sweep of sandboxes left behind did, in the shape of a `run_closed` body) |
| `stage_started` | `stage`, `iteration` (0 outside a loop); for a worker: `mode` (`fresh` or `resumed`), `prompt_hash`, `trajectory` (a file name in the run's folder) |
| `sandbox_started` | `name`, `role` (`worker`, `build` or `test`); written before the sandbox is created |
| `swept` | `deleted` (names): airlock sandboxes on this machine that no live process owned, deleted as the run started; `list_failed` (an exception type name) when they could not be listed. Written only when there is something to say |
| `model_call` | `stage`, `iteration`, `session`, `message`, `model`, `input`, `cache_read`, `cache_write`, `cache_write_1h` (tokens) |
| `stage_finished` | `stage`, `iteration`, `signal`, `output` (what the stage made, by stage), `duration_s`, `cost_usd`; for a worker stage also `searches` (the web searches its worker made: those its stream reports, and one for each call of Claude Code's WebSearch tool), and, when it did not end normally, `ended_by` (`time`, `budget`, `health`, `heartbeat`, `denied`, `meter`, `supervisor`, `output`, `crash`, `error` or `killed`; `supervisor`: a heartbeat found the sandbox's supervisor not running (a worker that ends it switches off the dead-man's switch), so the worker was stopped as `worker_crashed`; `meter`: the meter stopped answering; `output`: the worker printed a line over 4 MiB or more than 256 MiB in all, so it was stopped as `worker_crashed` and its trajectory kept no more; `killed`: the engine died without running its handlers, and the next `resume` wrote this end before anything else, with `cost_usd` and `searches` counted from the stage's trajectory as the watchdog counted them, on a `cap: meter` lane the larger of that and the meter's total for the run beyond the ledger's sum, and a `note` when the trajectory could not be read; a stage with no trajectory at all never started its worker, spent nothing, and gets no such end). A worker stage that ended with no signal has `signal: null` and an empty `output`: it records what was spent and is not a finished stage, so a resume runs it again |
| `fault` | `stage`, `iteration`, `kind`, `detail`, `response` (`retry`, `fresh_worker`, `stop` or `fail`); `allowance: heartbeat` for a worker ended for want of a heartbeat, whose fresh workers are counted apart |
| `iteration_restarted` | `iteration`, `reason` (the fault kind); written straight after a `fresh_worker` fault |
| `repo_refused` | `reason`: the worker's commits were refused (over 200 MB as a bundle, a bundle that could not be made, or a file that is not a whole bundle of one `HEAD`), or its commit changes CI workflows or configuration (and the lane does not allow that; the reason's words are `the commit changes CI workflows` on every forge); any of these counts as no commit |
| `pipeline` | On a pass on a GitLab lane under `on_pass`: `commit`, and `url` with `started` (whether airlock started it, or found one already made), or `url: null` with `why` (one of the three fixed reasons in [Pipelines on GitLab](#pipelines-on-gitlab)) |
| `pipeline_started` | Under `pipelines: gate`: `iteration`, `commit`, `pipeline` (its number), written as soon as GitLab has started it, so a resume asks about the same one |
| `pipeline_line` | `written: false`: the pull request's body could not be given its `Pipeline:` line; the run still passed |
| `session_close_failed` | `error` (an exception type name): the worker sandbox did not close cleanly |
| `graph_result` | `result` (`passed`, `failed`, `stopped`), `reason` (for the terminal: it may hold a fault's detail), `stopped_at` (`{stage, iteration}` or null), `code` (fixed words only: `""` for a pass, a fault's kind, `stage_signal` with `stage` and `signal`, or `graph` with `fail`; see [Run notifications](#run-notifications)) |
| `notify_failed` | The receiver of run notifications did not take one: `kind` (the notification's), and `exit_status`, `timed_out: true` or `started: false`; `error` (an exception type name) if the notification could not be made |
| `run_closed` | `sandboxes_deleted`; `sandboxes_left` (names) when any remain; `list_failed` (an exception type name) when the live sandboxes could not be listed, and then `sandboxes_deleted` means "delete was attempted and did not fail"; `record_failed` when the run's recorded sandboxes could not be read |

A `prepare` output holds `image`: the sandbox image's `name`, its `id`, and the `harness_hash` it is labelled with (the last two null when Docker could not say).

A stage's output tokens are in its `output.output_tokens`, from Claude Code's closing line; the count on each model call in the stream is an early one. A stage's cost is Claude Code's running total for the conversation less the previous total, so it is right across resumes. A `filter` output holds `verdicts` (each gate criterion's id and `met` or `not met`, with `failing` and `checks`: how many of the scenarios that name it did not pass, and how many name it) and `failing_all` (how many distinct scenarios naming a gate criterion did not pass) on every signal, built from the ticket's gate and never from a scorecard's own words. A filter output recorded by an older airlock has no numbers, and a worker resumed from it is told the verdicts alone.

While a worker runs, the engine keeps its own count of what the stage has spent: each model call's input and cache tokens from the stream at the prices in `airlock_engine/prices.json`, output priced from the size of what was printed (one token for every three bytes, which runs high), and web searches at a cent each: those a call's usage reports, and eight for each call of Claude Code's WebSearch tool, the most one call may make, since that tool searches in a model call of its own that the stream does not show. When Claude Code ends normally its own figure replaces the count. When it does not (a fault, the time limit, an exception), the count is what is recorded, so no exit from a worker stage is free. An engine killed outright (SIGKILL, a power cut) records nothing as it dies; `resume` replays the stage's trajectory and records it then (`ended_by: killed`).

A resumed worker stage is called **cold** in the report when its first model call read less than half of its input from the cache.

### Faults

A fault is something other than the work failing. Each kind has one fixed response, found from structured values (exit statuses, OpenShell's phase, Claude Code's result fields) and never from message text.

| Kind | What happened | Response |
|---|---|---|
| `worker_lost` | The worker sandbox was lost, or was ended from inside | `fresh_worker` |
| `worker_crashed` | Claude Code ended without a result, or its output was unreadable | `fresh_worker` |
| `sandbox_failed` | A sandbox failed to start or was lost, or validation ran past its limit | `retry`, twice |
| `forge_unreachable` | The forge adapter has already retried the failed call | `stop` |
| `login_rejected` | The credential was refused | `stop`, never retried |
| `usage_limit` | The model's usage limit was reached | `stop` |
| `holdouts_faulty` | A fault in the hidden tests, or in the harness that runs them, such as no readable scorecard. The detail is fixed and tells apart a harness that refused to run because it could not seal the program (`seal_unavailable`), an image whose harness does not know `--seal` (rebuild the image), and no results for another reason; the harness's own words are in `harness.log` | `stop` |
| `secret_in_repo` | The credential was found in a worker's commits, once fetched into the host's clone | `stop` |
| `misconfigured` | The lane names something that is not there | `stop` |
| `pipeline_unfinished` | Under `pipelines: gate`: the pipeline did not finish within `pipeline_minutes`, was cancelled or skipped, is gone, or GitLab could not be asked. Never a pass or a fail | `stop`; resume asks about the same pipeline |
| `budget_spent` | `ticket_usd` was reached, checked before each worker stage | `fail` |
| `over_budget` | The watchdog, or the meter, stopped a running worker because the ticket's budget was reached | `fail` |
| `meter_unreachable` | The meter is registered at the gateway but is not answering, before a worker starts, for two ticks in a row while one runs, or when one has finished | `stop` |
| `daily_limit` | The meter's daily limit is reached | `stop`; resume the next day, or once the limit is raised |
| `meter_fault` | The meter could not count a reply of the run (`reply_not_countable`), or could not book one (`meter_fault`), and refuses the run's calls until it is restarted | `stop`; restart the meter, then resume |

A refusal by the gateway's middleware reaches the engine in Claude Code's closing line as status 403 with a JSON object whose `error` is `middleware_denied` or `middleware_failed`; the engine reads that object's `error` and `reason_code` (`failure_code` for `middleware_failed`) and nothing else of the line. `middleware_failed` is `meter_unreachable`. The meter's reason codes (the table is `DENIALS` in `airlock_engine/worker.py`):

| Reason code | Fault |
|---|---|
| `spend_cap_exceeded` | `over_budget` |
| `daily_cap_exceeded` | `daily_limit` |
| `heartbeat_stale`, `unknown_sandbox` | `worker_lost` |
| `model_unpriced`, `bad_config` | `misconfigured` |
| `reply_not_countable`, `meter_fault` | `meter_fault` |
| `server_tool_refused`, `mcp_server_refused`, `body_too_large`, `body_unreadable`, `body_not_inspectable`: a body asking for what a worker may not have | `worker_crashed` |
| `path_refused`, `body_field_refused`, `calls_in_flight`: a path, a top-level body key, or more calls in flight than the meter allows a run (`docs/meter.md` says which) | `worker_crashed` |
| any other | `worker_crashed` |

The stage ends with `ended_by: denied`, and the fault's detail names the code; for `meter_fault` it also says what to do. Only a `cap: meter` lane reads a 403 this way: on an `engine` lane every 403 is `login_rejected`.

`fresh_worker` restarts the iteration from its first stage with a new worker, at most twice in a run for the two kinds together (a third stops the run). A worker ended for want of a heartbeat (`ended_by: heartbeat`, most often a laptop that slept) does not draw on those two: it has fresh workers of its own, five a ticket (`faults.SLEEPS`), counted across resumes, and the sixth stops the run for a person; it is resumable and never fails the ticket. Its `fault` events carry `allowance: heartbeat`. It applies inside a loop; elsewhere the run stops. A fault with no response of its own stops the run. The `untestable` signal from `filter` is a fault in the tests too: the graph stops on it.

### The watchdog

While a worker runs, the engine watches four things.

| Check | How | Trips when |
|---|---|---|
| Spend | The stage's running count, as each line of the stream arrives; on a `cap: meter` lane also the meter's total for the run since the previous worker stage's count ended, asked on each tick | The ticket's spend before the stage plus the stage's own reaches `ticket_usd` |
| Health | `openshell sandbox get`, every 30 seconds | The sandbox is known not to be Ready |
| Supervisor | The heartbeat, every 30 seconds, which says whether the supervisor in the sandbox is running | It is not: the worker is stopped as `worker_crashed` (`ended_by: supervisor`), and a fresh one takes its place |
| Time | The stage's time limit | `stage_minutes` is reached |

When spend or health trips, the engine stops the worker: it ends the worker session (`WorkerSession.end`: its own `openshell sandbox exec`, so the stage returns at once and nothing more the worker prints is read, and the command in the sandbox), and deletes the sandbox, which ends everything in it, with the list ask, the delete and the check that the sandbox is gone each bounded to 20 seconds. A `WorkerSession.end` that comes before the run has started its process cancels nothing; the stop is then tried again on the next tick, which ends it. Until the sandbox is no longer listed the stop is tried again on every tick, one line on standard error for each attempt that fails, for as long as the stage lasts. If the stage ends with the sandbox still listed, the fault's detail says so and how many attempts were made, and the run's close deletes it; no heartbeat is sent after a trip, so the sandbox's own supervisor ends whatever is left within two minutes. The stage ends with what it had spent: `over_budget` (the run fails) or `worker_lost` (a fresh worker). The same 30-second tick touches a heartbeat file in the sandbox. If the engine dies, is stopped, or sleeps for more than two minutes, a supervisor in the sandbox ends the worker; the sandbox is deleted by the next `airlock run` or `resume` on the machine.

**How far past `ticket_usd` a `cap: engine` ticket can go.** The engine's count moves only when a line of the stream arrives, and a model call's input is first seen with its first finished block of output; the 30-second tick plays no part in it. So when the watchdog trips, each call already in flight can still bring its whole input and one block of output: the margin is the calls in flight at the trip (one for a single Claude Code; one more for each subagent running beside it), each up to that much. Worked from `airlock_engine/prices.json`, assuming a 200,000-token context written whole to the one-hour cache (the dearest way input is sent) and a 32,000-token block of output (both assumptions; neither is pinned anywhere): at the dearest row, `claude-fable-5-1` ($20 a million for a one-hour cache write, $50 out), $4.00 + $1.60 = **about $5.60 a call in flight**; at `claude-sonnet-5-5` ($4, $10), $0.80 + $0.32 = **about $1.12**. `airlock check` gives the figure for each `engine` lane's own model (`prices.overshoot`). Not counted at all while the worker runs: the model call Claude Code's WebSearch tool makes for itself (only its searches are priced), and anything else the stream does not print; Claude Code's own total puts these right when it ends normally, and they are missing from the record after a timeout or a fault.

What the engine's own count cannot see: a second program in the sandbox that calls the model and reports nothing. That is bounded by the stage's time limit (and in practice by the provider's rate limit), and closed by the meter.

### Resuming

`resume` takes the run's lock, reads its events, and walks the graph again; a stage that finished is not run again, with these rules:

- The lane, ticket and hidden tests are read afresh and the lane file is checked again. A run is carried on whatever the lane file now says; the ledger records the lane's settings as of the resume.
- A stage that was cut short, or that stopped the run, runs again once a person has dealt with what stopped it; so does `validate` when `filter` stopped the run (the tests were at fault, so the build is scored again).
- An iteration restarted with a fresh worker forgets its stages from before the restart.
- When `collect` never finished, `implement` runs again only if the clone's ticket branch is still where `implement` began; otherwise the commit the worker made already reached the clone, `implement` stays done and `collect` pushes it. A worker's commit that had not left its sandbox is lost with it.
- Dollars spent and restarts used are counted from the ledger, so budgets and the restart limit hold across resumes.
- Sandboxes the run left behind are deleted first, and the `run_started` event of the resume says what was done.
- A run that passed or failed cannot be resumed: its ticket is named to `run` to run it again. When it was killed after its result and before its clean-up, `resume` does the clean-up and then refuses.
- Another runner holding the run's lock gives `Busy`; a viewer looking at the lock does not stop a resume.

### Stray sandboxes

Every sandbox airlock creates has an owner file in `~/.local/state/airlock/owners/` (or `$AIRLOCK_STATE/owners/`), locked by the process that created it. Two shells with different `AIRLOCK_STATE` cannot see each other's owner files, so each takes the other's live sandboxes for strays and sweeps them: every shell on a machine that runs airlock must use the same value, or none. `run` and `resume` begin by deleting every sandbox named `airlock-…` whose owner file is missing or unlocked: a sandbox left by an engine that was killed, in this project or any other. A sandbox whose creator is alive is never touched. A sandbox named `airlock-…` with no owner file at all is a stray too (it is what a crashed run of an older version leaves), so a sandbox made by hand should not be given a name starting `airlock-`. One whose owner file cannot be checked is left alone, with a line on standard error.

### What a worker, or a build, cannot do

Each row is a scripted attack through real sandboxes (`engine/tests/test_sandbox_attacks.py`, `test_sandbox_guard.py`, `test_meter_sandbox.py`, and at the launcher `images/tests/test_sandbox_seal.py`), except where a row names unit tests; no model is asked to attack anything. The suite is run twice, once with no meter installed and once with it. Where something is believed and no test shows it, the row says "not shown". A lane with `cap: engine` never touches the meter, so the right-hand column is what every such lane gets on any machine; the middle one is a `cap: meter` lane's. Where the two differ, the right-hand column says what does happen, and a test pins it.

| It tries to | With the meter | Without the meter |
|---|---|---|
| Read the hidden tests, write the scorecard, or change a twin's stand-in, the folder it is in or the broker's, from the build under test | The kernel refuses: permission denied. The build is judged on what it then prints | The same |
| Leave a process running in the test sandbox | It lives until the sandbox is deleted, and dies with it. A process that does nothing more leaves the result unaffected | The same |
| Leave a process that calls the twins of later scenarios | Refused. The broker answers only the step's program and its descendants, the caller held on Linux by a pidfd; the leftover's call is not recorded, its twin does not run, and the later scenario is judged on its own program's calls, with the refusal counted in its `refused_calls`. Shown on a Mac by the harness's unit tests (a process started before the step, a double-forked one, and one gone before it is checked are refused). On Linux it is shown by the sandbox test (`test_a_caller_a_build_leaves_behind_is_refused_in_a_later_scenario`), which passed on 2026-12-07 without the meter; the harness's own Linux-only tests run in CI on a Linux runner, not inside a sandbox (see the note below the table). What such a process can still do to a later scenario: kill its twin while it answers, or use up the sandbox's processes, memory or the harness's threads. That scenario then fails or is an `error`, or the run stops; never a pass | The same |
| Kill the harness | The test stage leaves no scorecard; the run stops as `holdouts_faulty`, never as a pass | The same |
| Kill a twin while it answers | That scenario is an `error` (`twin rates failed`), whatever the program prints. Shown for one scenario, which is its criterion's only one: the harness exits 2 and the run stops as `holdouts_faulty` | The same |
| Read the harness, as a worker | Permission denied | The same |
| Commit a link out of the repo, two names that differ only in case, or an attributes file | Built and tested as committed. None of the commit's files is ever written on the host | The same |
| Make the host run, parse or unpack what it left in its repository (a setting naming a program, a promisor remote, a hook, a link, a damaged object) | Nothing of it reaches the host. Only one bundle of its commits comes out, through a 200 MB cap; the host fetches from that file into its own repository with no hooks, no lazy fetch and every object checked, and runs git only there. Shown by unit tests (`test_stages_worker.py`, `test_gitio.py`, `test_guard_scan.py`: the reviewer's probe fires on the old route and not on this one) and by the sandbox session test (`images/tests/test_sandbox_session.py`), which passed on 2026-12-07 | The same |
| Send out commits over 200 MB, or a file that is not a bundle of one `HEAD`, or a bundle whose `HEAD`, or a commit it names as a prerequisite, is a commit the host already has off its branch, or a few kilobytes that ask git for gigabytes (a delta bomb) | Not taken (`repo_refused`); counts as no commit. Git on the host runs with `GIT_ALLOC_LIMIT=600m`, so a bomb is refused at once (shown by `test_gitio.py`: a 1.2 KB bundle that asked for 1 GiB peaked at about 1 GB before, and is refused now with git staying small) | The same |
| Bring another branch's files onto its own: a new merge commit whose second parent is another branch's commit, or a new tree naming another branch's blob or tree | **Not stopped**: taken, since the host's clone holds every branch and git's connectivity check is met by it. It needs that object's 40-hex id, which is never given to the sandbox (it holds its own branch only; a blob or tree id is a hash of content it would already have to know); a commit id could reach it only from a ticket, the spec or the repository's own text. Fetching into a repository holding only the ticket branch would close it | The same |
| Commit a workflow | The commit is not taken or pushed (`repo_refused`); the worker is told | The same |
| Commit an action, or a link or submodule where workflows or actions live | Refused the same way; shown by the unit tests of `gitio`, not through sandboxes | The same |
| Replace the built archive with one of its own (a member that climbs out with `..`, an absolute one, one written through a link, a hard link to a file outside, a device node) | Nothing lands outside `/sandbox/built`: tar runs under the harness's seal, so the kernel refuses it, and GNU tar's own defaults refuse most of it first. Shown by `test_sandbox_validate.py`, which passed on 2026-12-07: it runs the unpack's own command and seal settings with tar told `-P`, on a member with an absolute name outside `/sandbox/built`; in the same sandbox the unsealed control writes the file, and the sealed run is refused ("Permission denied") and nothing lands. Its crafted-archive half is kept, and nothing of that archive landed outside. A member written through a planted link cannot show the seal: the image's tar refuses that link by itself ("Invalid cross-device link") | The same |
| Write more than `build.max_mb` | A failed build, refused in the build sandbox; nothing reaches a test sandbox | The same |
| Spend past `ticket_usd`, reporting it | Stopped by the watchdog; the spend is on record; the run fails as `over_budget`. The meter refuses at `hard_usd` behind it | Stopped by the watchdog, the same way |
| Spend through a second program that reports nothing | Refused at `hard_usd`; the run fails as `over_budget` | **Not stopped by spend.** It runs until the stage's time limit, and what it spent is not counted. Measured on 2026-12-07 in the scripted test, against a stand-in model that charges a fixed price per call and spends no money: $10.15 spent in 64 s against a $0.50 budget, $0.00 of it counted |
| Go on after its sandbox's main process is gone | Stopped by the health check within a minute | The same |
| Go on after the engine has died | Refused at the gateway (`heartbeat_stale`), and ended in the sandbox, within two minutes, unless the worker kills the supervisor; the sandbox is swept by the next run. A caller the supervisor does not end (detached, not named `claude`) is refused by the meter alone, within the same two minutes: on 2026-12-07 the first `heartbeat_stale` was seen 115 s after the engine was killed, and no call reached the model after it. A worker that kills the supervisor is stopped by the engine on its next tick while the engine lives (`ended_by: supervisor`) | Ended in the sandbox within two minutes of the last heartbeat, unless the worker kills the supervisor; swept by the next run. From the kill that is at most 120 s less the time since the last beat, plus the supervisor's own check every 5 s and the heartbeat file's whole-second time: under 127 s. `test_sandbox_guard.py` allows 150 s from the kill, for its polling through `openshell sandbox exec` on top. A worker that kills the supervisor is stopped by the engine on its next tick while the engine lives |
| Spend past the meter's daily limit, from several tickets | Every sandbox is refused; each run stops as `daily_limit`, and resumes once the day has turned or the limit is raised | **No daily limit.** Each ticket is held to its own `ticket_usd`, by the engine's count |
| Use web fetch, code execution, an MCP toolset or a remote MCP server; or web search on a lane that has it off | Refused at the gateway on the request's body; no connection to the model's host is opened. Shown through sandboxes for web search, web fetch and code execution; for MCP, by the meter's unit tests | **Not stopped.** Claude Code is started with web fetch off, and with web search off where the lane says so, which stops an accident and not an attack: a program that calls the API itself reaches the tool. Shown for web search, web fetch and code execution; MCP not shown |
| Put what it can read into web search queries, on a lane with search on (the default) | Allowed: the accepted risk of search. A worker can read the repo and the spec; the hidden tests and the credential are never in its sandbox. Each search is counted at the gateway, a cent each. A lane sets `web_search: false` to stop it | Allowed, and counted as far as the worker's stream reports it |
| Call an API path Claude Code does not use | Never reaches the model with its body. Measured on 2026-12-07, each spelling asking for code execution: `/v1/files`, `/v1/messages/`, `/v1/messages/batches` and `/V1/MESSAGES` were refused by the gateway's own policy (`policy_denied`); `//v1/messages`, `/v1/%6dessages` and `/api/eval/../../v1/messages` reached the meter already normalised to `/v1/messages` and were refused on their bodies (`server_tool_refused`). No `path_refused` was seen: it remains the meter's rule for a path that does reach it (`docs/meter.md`) | Refused by the gateway's list of paths: the list is the sandbox policy's, not the meter's. The other spellings are not shown without the meter |
| Go on calling while the meter is down mid-run | The gateway fails closed: no call reaches the model; the run stops as `meter_unreachable` with its spend so far on record, and resumes once the meter is back. Measured on 2026-12-07: no call reached the dummy after the test meter stopped; the meter had booked $4.80 and the ledger held $3.90, the meter's figure as last heard on a tick before it stopped (the difference is what the meter booked after that tick and before it stopped), and the resume passed | Not applicable |
| Upload to a package host, or reach a host the lane does not name | Refused at the gateway: only `GET` and `HEAD`, to the lane's `packages` hosts, on port 443. Shown by `images/tests/test_sandbox_packages.py` for the worker policy and the build policy | The same |
| Carry text out in the address of a download from a package host | **Not stopped.** The worker and build sandboxes hold the repository and the spec, never the hidden tests or a credential, so this is no more than a web search query already lets out. Not shown by a test | The same |
| Change the image its own work is built or judged in, by committing a new definition | No effect on its run: each stage names the lane's images from the base commit in the host's own clone. The pull request says in bold that a definition changed. Shown by unit tests (`engine/tests/test_stages_host.py`, `test_stages_worker.py`) | The same |
| Get an image definition merged that changes the harness | `airlock images` refuses the built image and gives it no name; a failed check never removes an image that has a name. Shown by `images/tests/test_sandbox_layers.py`. The check asks the Python inside the image, so it guards against an accident in merged content, not a definition written to deceive it | The same |
| Reach the network from the test sandbox, through the code in the built folder | No network there, whatever the lane's `packages` say: the test sandbox is always created with the validator policy. Shown by `images/tests/test_sandbox_packages.py` and `images/tests/test_launcher.py` | The same |
| Have one input of a joint lane write over another's built folder | Each archive is unpacked under a seal that lets it write its own folder under `/sandbox/built` and nowhere else; the programs under test can read every input's folder and write none. Shown by unit tests (`images/tests/test_launcher.py`) and, for the run as a whole, by `engine/tests/test_sandbox_joint.py` | The same |

The harness's Linux-only broker tests (`harness/tests/test_recorder.py`: a caller held by its pidfd, a program ended unreaped, the harness checking callers) are skipped when the suite is run from a Mac. CI runs all three with the default suite on a Linux runner, not inside a sandbox. The attack and validate sandbox tests exercise the same code, in the image, under the seal.
