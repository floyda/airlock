# Changelog

What each release of airlock changed, newest first. Each release adds its section here in the pull request that bumps the version; the GitHub release carries the same words.

## 0.4.0 (14 December 2026)

airlock 0.4.0 adds a third kind of lane, the agreement lane, which works out the hidden tests' expected answers from the spec and writes them as scenarios. A run can now be watched live or replayed, a project's own CI can gate a run on GitHub and GitLab, and an owner can hide that airlock was used at all.

### Agreeing on the expected answers

- **Agreement lane** (`agree` key). Two or more readers each work out the expected result of every case in a chunk from the spec alone, in fresh sandboxes with no repository and web search off. The host compares their answers exactly, as JSON. Agreed answers go to `answers/<chunk>/<run>/agreed.json`; a disagreement hands the run back with `disagreements-<round>.json`. Nothing reaches a forge (#10).
- **Scenarios stage** (`agree.scenarios: {template, holdouts}`). When a chunk is agreed, the host writes one hidden-test scenario per case from a template the owner writes once. No model is asked. Each scenario names the spec by its hash, and `airlock check`, `run`, `resume` and `feedback` refuse hidden tests whose scenarios come from two specs or from a spec that has since changed.
- **Feedback is a spec edit.** `airlock feedback` on an agreement run takes the owner's edit to the spec, adds a dated note to `CLARIFICATIONS.md`, commits both in the spec's checkout (no push), and runs both readers again, so readers and later workers read the same words. A note that names a case id, or a spec with no edit, is refused. It also refuses a note, or a line the edit adds, that quotes any case's input word for word (`agree.quote_min`, default 6 characters) (#39).
- **Re-agree only what changed** (`recheck: {model, usd}`). After a spec edit, a checker gets the spec diff and the chunk's cases (never the old answers) and lists the cases the edit may touch; only those are read again. Any doubt reads every case, and `run --whole` forces it.
- **The disagreement explainer** (`agree.explain: {model, usd}`). When a round does not agree, one more worker reads the spec and the disagreeing answers (readers by number, never by model) and writes a short report on the gap in the spec. It never picks an answer. `airlock explain RUN` runs it again.
- **Reader prompt:** a reader is told to list the spec folder on its own and read every file in it.
- **Skills:** `airlock skills list` and `airlock skills install` copy airlock's Claude Code skills to `~/.claude/skills/airlock-<name>/`. The first is `fix-agreement-spec`, which helps the owner word a spec fix after a hand-back.

### Watching runs

- **`airlock export [RUN] [--html]`** writes a run's whole story as JSON, or as a replay page that opens from disk with nothing loaded from anywhere.
- **`airlock serve`** is a live dashboard at http://127.0.0.1:8470/ (this machine only). It shows every run, follows one as it goes, and reloads the lane file when it changes. Agreement runs show each reader at work; a CI panel shows the pipeline or workflow runs in the forge's own words; ticket text and feedback are shown as Markdown.
- **Run notifications** (`notify` key). A program the owner names is handed a fixed JSON summary of each run started, attempt, run ended and refusal. It can never change a run. `airlock notify --test` sends a made-up one (#9).
- **`airlock spend`** gives spend by lane, from the ledger, for today, the last 7 days and in all. `airlock report` shows the cache hit rate.

### Pipelines

- **Pipeline gate** (`pipelines: gate`). Once every hidden criterion is met, the project's own CI must be green too. A red run sends the worker round again with each failed job's name and log tail, cleaned and capped.
  - GitLab starts a branch pipeline, or the merge request's pipeline once one is open, and judges merged-results pipelines too (#13, #40).
  - GitHub starts nothing: it waits for the workflow runs the push started and judges them once they are quiet.
- `allow_workflows: true` is refused with `gate` on either forge.

### Hiding the tool

- **`footprint`** key (#14): image definitions kept on the host, a neutral base build argument, a branch name template, a plain pull request body, and refused `words` and `criteria` in commits. With any `footprint` key, the worker's commits carry no `Co-Authored-By` trailer.
- `criteria: all` refuses every criterion id of the hidden tests in a commit, not only the gate's. On a plain-body lane with `words` or `criteria`, a ticket that holds one is refused (#41).
- `airlock init --no-contract` writes nothing into the repository.

### Hidden tests and the harness

- **Hidden checkers** (#8): a scenario can judge output by an owner's sealed program, for answers that are a property, not a value.
- **`airlock-harness stubs`** (#12) proves every scenario fails against simple stand-in programs before any good build exists.
- `airlock check` notes scenario files the scenarios stage did not write unless their first line is `# hand-written: <why>`.

### Other changes

- Every pull request's body opens with the size of the change; `review: {max_added_lines: N}` flags a large one (#11).
- **`protected: [paths]`**: a commit that changes one is refused, like CI files.
- The worker is told its sandbox holds the build's image and to run the build itself before it finishes; the project contract says where a tool for checking its own work belongs.
- The spec's `.git` is no longer handed to any sandbox and no longer counts in the spec's hash. A spec folder that is a git checkout gets a new hash once.
- airlock needs git 2.44 or newer; `airlock check` and `run` say so.
- Every package now says 0.4.0. The harness's version is in its source, so a base image built before 0.4.0 must be built again with `airlock-sandbox build-image`.

### Tried for real

A second worked example was run end to end on gitlab.com with this release's features: agreement, scenarios, two tickets, the pipeline gate and the dashboard. It was run again on the release's code on 14 December and passed ($4.26). The GitHub gate and the GitLab merge request pipeline were each tried on the toy.

Not tried: merged-results pipelines on a real GitLab (they need a paid tier), the `docker`-marked tests, and a full base build from the tag. See `docs/interfaces.md` and `docs/operating.md`.

## 0.3.0 (10 December 2026)

airlock can now take its credential from a command, and its base image from the lane file, including one built on a network that intercepts TLS.

- Credential from a command: a lane's `credential` names a `file` or a `command`, never both, for example `command: [security, find-generic-password, -s, airlock-claude, -w]`. The command runs with no shell each time a worker sandbox starts; a failing, empty or slow one stops the run as `misconfigured` without showing anything it printed. `airlock check` never runs it, and now notes a credential file that others than its owner can read (#1).
- Base image from the lane file: a top-level `base_image` (`name:tag` or `name:tag@sha256:<digest>`, optionally with a registry host) is used for every sandbox, check and layer build. airlock never pulls it. With a lane file, `AIRLOCK_IMAGE` is no longer read; it still names the image for the `airlock-sandbox` commands (#3).
- `airlock-sandbox build-image --name NAME [--build-arg KEY=VALUE]...` and a new `airlock-sandbox check-image NAME`, which checks an image's harness by its label and by running the harness inside it.
- Networks that intercept TLS: put the network's authority (`*.crt` or `*.pem`) in `images/extra-ca/` and the build trusts it. The folder is mounted for one step, never copied, and git ignores it. `images/Dockerfile` takes `BASE` and `UV_IMAGE` build arguments, defaulting to the same pinned digests, so a mirror can be used (#4).
- Every package now says 0.3.0. The harness's version is in its source, so a base image built before 0.3.0 must be built again with `airlock-sandbox build-image`.

Not tried: the `docker`-marked tests, a full base build from a tag, and OpenShell starting a sandbox from a digest-form name. See `docs/operating.md` and `docs/interfaces.md` ("The base image").

## 0.2.0 (9 December 2026)

airlock can now deliver to a project on GitLab (gitlab.com or a self-hosted host), through `glab` on the host.

- Lane file: `repo: {forge: gitlab, host: gitlab.example.com, name: group/sub/project, base: main}`; `host` defaults to gitlab.com.
- Merge requests: opened ready on a pass, `Draft: [not passing] ...` on a hand-back, carried on by `airlock feedback`.
- Pipelines (`pipelines: on_pass`, the default): pushes carry `ci.skip`; on a pass airlock makes sure one pipeline has run for the final commit. Opening a merge request starts the project's own merge-request pipeline if it has one, a handed-back draft's too.
- A worker's commit that changes the CI configuration is refused, as on GitHub.
- `airlock check` says what the project's pipelines would run.

Tried for real on gitlab.com: a pass, a hand-back and feedback. Not tried: a self-hosted instance, an older GitLab, a pipeline whose jobs really execute. See `docs/interfaces.md` ("Pipelines on GitLab") and `docs/trying-it-at-work.md`.

## 0.1.0 (8 December 2026)

The first documented release.

- A README, a page for each kind of reader, and five diagrams: start at the README.
- `airlock feedback`: a run that was handed back carries on, on the same branch and pull request.
- A run that cannot pass is handed back as a draft pull request with the counts, their trend and what the worker found unclear.
- CI on every push: the default suites, the two documentation checks and a secret scan.

What was learned, with the figures: [docs/results.md](https://github.com/floyda/airlock/blob/v0.1.0/docs/results.md).
