# Interfaces

The formats and command lines every part of airlock agrees on.

## A hidden-tests folder

```
airlock.yaml      the manifest
scenarios/*.yaml  one hidden test per file
fixtures/         input files and expected-output files
twins/            fake dependencies (executables)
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
generators:                       # executables in this folder (optional)
  - generators/rounding
broken_builds:                    # optional
  - name: fixed-rate
    path: broken/fixed-rate       # a built folder inside this folder
    must_fail: [AC-04]            # criteria this build must not meet
```

Names (project, criteria, entry points, twins, broken builds, scenario ids) are 1 to 64 characters from `A-Z a-z 0-9 . _ -`, starting with a letter or digit.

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
- The entry point's environment is `PATH`, `HOME` (the working folder), `LANG=C.UTF-8`, plus the step's `env`.
- Placeholders, in `args` and `env` values: `{twin:NAME}` is the path of an executable that stands in for that twin; `{work}` is the working folder.
- A match is exactly one of: `not_empty: true` (at least one byte, whatever it is; for "prints a message"), `exact` (the bytes of this text), `json` (equal as JSON; member order and whitespace ignored; `1` and `1.0` are equal, `1` and `true` are not), `file` (the bytes of a file in `fixtures/`, as it was when the folder was loaded: the harness reads every fixture once, before any scenario runs).
- Output that holds `NaN`, `Infinity` or a key twice in one object is not JSON. A `json` expectation must hold only JSON values: quote dates (`"2026-12-04"`), and no sets, binary, `.nan`, `.inf` or keys that are not text.
- A file named in `expect.files` must be a regular file the program left in the working folder. A link (even to the right content), a FIFO or a folder there fails the step; the harness never follows a link in the working folder. Files the harness writes there (`files`, `save_stdout`) replace whatever the program left at that name.
- `twin_calls` lists the calls a twin must have received **during that step**, in order. Each entry may give `args`, `stdin`, both or neither. `[]` means the twin must not be called.
- Anything not listed here is refused.

## Twins

A twin is an executable. The program under test is handed a stand-in that records each call and passes it on: same arguments, same standard input, and the twin's output and exit status come back unchanged. `twin_env` adds environment variables for the twin.

A twin that exits with status 70, cannot be started, or runs longer than 30 seconds has failed, and so has a twin still running when its step hits the time limit: the scenario's result is `error`, not `fail`, and the reason names the twin (`twin rates failed`, `twin rates did not finish`). A program that stops waiting for a twin, or kills it, and then finishes its step in time has made its own choice: that is not an error, and the call still appears in `twin_calls`.

## Generators

A generator is run as `<generator> <seed>` with the hidden-tests folder as its current directory. It prints scenarios to standard output as a YAML stream (documents separated by `---`) and exits 0. The same seed must give the same output. Its output is limited to 16 MiB and its run to 60 seconds; when it ends, any process it left behind is killed.

`validate` runs every generator twice with seed 0 and checks what it prints like a scenario file; a generator that fails, prints anything that is not valid scenarios, or prints different bytes the second time makes `validate` exit 2, naming the generator. `run` and `mutants` run them once with their seed.

## The scorecard

```json
{
  "schema_version": 1,
  "harness_version": "0.1.0",
  "project": "toy-converter",
  "holdouts_hash": "sha256:...",
  "build_label": "abc123",
  "seed": 0,
  "started_at": "2026-12-04T10:00:00+00:00",
  "duration_s": 1.2,
  "scenarios": [
    {"id": "convert-uses-live-rate", "criteria": ["AC-04"], "result": "pass",
     "step": null, "reason": null, "duration_s": 0.05}
  ],
  "criteria": {"AC-04": "met"}
}
```

- A scenario's `result` is `pass`, `fail` or `error`. `step` (counted from 1) and `reason` are set when it is not `pass`.
- A criterion is `not_tested` with no scenarios; `not_met` if any of its scenarios failed; otherwise `error` if any could not be judged; otherwise `met`.

## What the harness does not defend against

The program under test runs as the same user as the harness. Until it runs as a different user (planned hardening), a hostile program can do the following:

- Find and rewrite the twin call logs and the stand-ins, so `twin_calls` can be made to pass.
- Change twins or broken builds in the hidden-tests folder while scenarios run. Fixtures are safe: the harness reads them once, before any scenario runs. The hash taken after the run catches any change that is not put back.
- Leave a process running after its step by starting it in a new session (`setsid`). The harness kills the step's process group, not such a process.
- Leave a process running after a step that timed out, whenever the harness runs in a sandbox. A sandbox refuses a signal to a process group, so the harness kills only the program it started. Anything that program started lives until the sandbox is deleted.

`twin_calls` and the tamper check are reliable against honest mistakes in a build, not against a hostile build.

## Commands

```
airlock-harness validate <hidden tests>
airlock-harness run --holdouts <dir> --build <dir> --out <file> [--build-label TEXT] [--seed N]
airlock-harness mutants --holdouts <dir> --good <dir> [--seed N]
```

| Command | Exit 0 | Exit 1 | Exit 2 |
|---|---|---|---|
| `validate` | The folder is well formed and every generator works | | It is not; the problems are on standard error |
| `run` | Every criterion is `met` | Some criterion is `not_met` or `not_tested` | The folder is malformed, or some criterion is `error` |
| `mutants` | The good build meets everything and every broken build is caught | Otherwise | Malformed folder, or an `error` anywhere |

Any fault in the harness itself (an unreadable folder, an `--out` that cannot be written) also exits 2, with one line on standard error.

`mutants` prints a JSON report: `{"ok": bool, "error": bool, "good": {"ok": bool, "criteria": {...}}, "broken": [{"name", "must_fail", "caught", "criteria"}]}`. A broken build is caught when every criterion in its `must_fail` is `not_met`.

```
airlock-sandbox build-image
airlock-sandbox validate --source <dir> --build-cmd <shell command> --built-dir <relative path> --holdouts <dir> --out <dir> [--label TEXT] [--seed N] [--mutants]
airlock-sandbox worker --repo <dir> --spec <dir> --out <dir> [--token-file FILE] -- <command...>
```

`validate` writes `scorecard.json`, `build.log` and (with `--mutants`) `mutants.json` into `--out`. It exits with the harness's status, or 3 when the build command fails, or 2 when a sandbox step fails. When the test stage leaves no scorecard, the error on stderr ends with the last line the harness printed. That line can name a hidden test, so it is for the operator and is never passed to a worker. Called from Python, `validate` takes `on_start(role, name)`, called as the build and the test sandbox start, and `test_limit`, the harness run's time limit in seconds.

`worker` writes `stdout.txt`, `stderr.txt` and `repo/` into `--out` and exits with the command's status. Five things a caller must know:

- `--out/repo` must not exist beforehand; if it does, nothing runs and the exit status is 2.
- The token never enters the sandbox. The launcher hands it to an OpenShell provider, which the gateway keeps until `openshell provider delete airlock-model`; the sandbox holds a placeholder, and only Claude Code's requests to the model API get the real value. With no token file the sandbox has no network at all. The next two points are a backstop.
- Every copy of the token in the command's output is replaced with `<redacted>` before the files are written, and in any error message.
- If the token is found anywhere in the repo that comes back (file contents, names, link targets, git objects), `repo/` is **withheld**: it is not written, a line on stderr says why, and the exit status is still the command's. A caller must check that `repo/` exists and not rely on the exit status. The design said "scrubbed"; withholding is what was built, because a scrubbed repo cannot be trusted.
- If the command times out, `--out` is left with none of the three, and the exit status is 2.
- If the command finished but the repo cannot be copied out (for example the sandbox died during the run), `stdout.txt` and `stderr.txt` are still written, redacted as above, there is no `repo/`, and the exit status is 2. The error on stderr says why the sandbox was not Ready, when OpenShell can tell: its phase, exit code, and the reason and message of each condition that is not true. The same text is added to any sandbox error from `validate`.

Inside a worker sandbox the repo is at `/sandbox/repo` (the command's current directory) and the spec at `/sandbox/spec`.

## A held-open worker

`airlock_sandbox.session.open_worker(repo=, spec=, credential=, on_start=)` starts a worker sandbox and returns a session. The caller must `close()` it; closing deletes the sandbox.

- `run(command, timeout=, on_line=)` runs a command in `/sandbox/repo`. It may be called any number of times. With `on_line`, each line of standard output is handed over as it arrives. Output is redacted for the credential before the caller sees it, line by line; the credential holds no line break.
- A command still running at its time limit is ended inside the sandbox, one process at a time, and `run` returns with `timed_out` set. The sandbox stays up.
- `pull_repo(dest)` copies the repo out and scans it. It returns `None`, or the reason the repo was withheld.
- `state()` returns why the sandbox is not Ready, or `""`.
- `on_start` is called with the sandbox's name as soon as it exists, so a caller can record it before anything else can fail.
- Errors a session raises are redacted for the credential too, as its output is.
