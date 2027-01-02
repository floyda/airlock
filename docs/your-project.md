# Your project

For the owner of a project airlock is to build: after this page you will know what your project must supply, how to write hidden tests that can be trusted, and what to do when a pull request reaches you.

Worker, sandbox, hidden tests, scenario, gate, iteration, handed back and round are explained in [How airlock works, and why](how-it-works.md); running airlock is in [Operating airlock](operating.md).

To be taken through all of this, install airlock's skills (`uv run airlock skills install`), open Claude Code in this clone and say "help me start a project on airlock". The `operate` skill explains each step, runs airlock once you have said yes to one sum for the whole job, leaves every merge to you, and asks you only what you alone can answer. It can also join a project that has already started ([Skills](interfaces.md#skills)).

## What a project supplies

| Part | Where it lives | Who sees it |
|---|---|---|
| A specification, with numbered acceptance criteria | A folder on the host | Every worker, as a copy |
| Hidden tests, one or more scenarios for each criterion | A folder on the host | The test sandbox only |
| A repository, with a build script and, optionally, two image definitions | GitHub, GitLab, or a local bare repository | The worker, its own branch only |
| For an agreement lane: cases (inputs only), an answer format and, optionally, a scenarios template | Folders on the host | The readers: the spec, one chunk's cases and the format. The template only the host |
| Tickets, each naming the criteria it adds (a run is judged on those and on what earlier tickets delivered) | A folder on the host | The worker, the one it is given |
| A lane file tying them together | The host | No sandbox |

`airlock init` starts one: two image definitions, a build script that fails with `no build yet` and [the project contract](project-contract.md) go into the project; the lane file and an empty tickets folder go outside it:

```
uv run airlock init <project folder> --lanes <folder outside it>/lanes.yaml --lane main
```

## The specification

The worker reads the specification; the hidden tests judge its criteria. Write it so that two people who never talk could build the same program from it.

- **Number every criterion** (`AC-01`, `AC-02`, ...) and make each one something a test can judge from outside the program: an exit status, an output, a file.
- **Make each criterion stand alone.** A worker learns only which criteria are met and how many scenarios under each fail. A criterion that needs a test to be understood cannot be met.
- **Decide the arbitrary things.** Which rule is checked first, the exact limit, the exact text of an error. A worker settles what can be inferred: given a copy of a specification with six exact statements blurred on purpose, it settled four alone. The two it could not were choices no reader could infer ([the experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)).

The specification folder is copied whole into each worker's sandbox, so it may hold nothing a worker may not see. `airlock check` refuses one that holds the hidden tests, the tickets, a credential file or the run records.

## The hidden tests

A hidden-tests folder holds a manifest (`airlock.yaml`) naming the criteria and the programs under test, one YAML file per scenario, and optionally fixtures, fake dependencies ("twins"), generators and broken builds. The format is in [Interfaces](interfaces.md#a-hidden-tests-folder); the toy's are in `examples/toy/holdouts/`.

### How they are written

Every expected result is worked out twice, from the specification alone, by two readers who cannot see each other's answer. A reader can be a person or a model; in the worked example both were models, directed by one person. A script compares the two. Where they differ, one reader misread, and the case is corrected; or the specification reads both ways, and the specification is fixed, by its owner, before the scenario goes in ([how expected outcomes are agreed](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-05-piece5a-holdouts-design.md#how-expected-outcomes-are-agreed)). The worked example's notebook records 280 cases agreed that way ([the roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md)).

airlock does this in an [agreement lane](interfaces.md#an-agreement-lane). The project puts its cases in chunks, one file of inputs to a case, and writes the shape of one answer as JSON Schema. With `writer` set in the lane, a model in a sandbox of its own writes the cases for each criterion that has too few, from the specification and the shape of a case, and says how many each criterion has. Whoever writes the tickets then need not see a case. Yours work beside its own. Each reader works in a sandbox of its own, from the spec, the chunk's cases and that format, with web search off. The host compares the answers by one rule, equal as JSON values, and writes the agreed ones to `answers/<chunk>/<run id>/agreed.json`, or hands the run back with a report of each case that did not agree and what each reader said. A reader that finds the specification does not decide a case answers `{"undecided": "<one paragraph>"}`, and the report gives that paragraph. Fix the specification (or the case), then `airlock feedback RUN FILE` commits your fix with a short note in `CLARIFICATIONS.md` and starts fresh readers on every case of the chunks handed back, with the other chunks the fix made stale. Name a different model for each reader where the account has them: two readers on one model can share a misreading. With `scenarios` set in the lane, each agreed chunk's answers become scenarios by a template the project writes once, beside the cases ([the scenarios template](interfaces.md#an-agreement-lane)); without it, turning them into scenarios is the project's own step, for example with a generator. Only an agreement lane's `scenarios` stage writes into a hidden-tests folder, and only the scenarios it makes. Agree every chunk on one spec: no ticket run starts on scenarios written from two.

#### After a hand-back

With `explain` set in the lane, a handed-back round is explained before the run ends: one more model, in a sandbox of its own, reads the specification and the cases that did not agree with what each reader gave, and writes a short report beside the disagreements report. It groups the cases by cause, quotes the words of the specification each group turns on, and sets out each reading side by side ("one reading: ...; another reading: ..."). It never says which is right. `airlock report RUN` prints it, and the live dashboard shows it in a folded panel; `airlock explain RUN` runs it again by hand. Nothing of it leaves the host or reaches a reader.

Then you decide what the specification means: that is the owner's choice, and the point of having readers who cannot see each other. Working the fix out with Claude, with the report, the specification and the cases open, is expected; Claude may draft the wording once you have chosen, and check it against the cases. airlock ships a skill for this, `fix-agreement-spec`: `airlock skills install` puts it in `~/.claude/skills/` ([Skills](interfaces.md#skills)). Edit the specification in place, write a short note of what changed and why, as specification text, and run `airlock feedback RUN FILE`: airlock adds the note to `CLARIFICATIONS.md` in the spec folder, commits the edit and the note together (it never pushes), and starts the next round. The note must say what the edit says and no more, and must not name a case id. Neither the note nor the edit may quote a case's input word for word: if it gave the very input of a case, that case's agreement would show only that both readers read the example, and a worker could fit its code to it. `airlock feedback` refuses one, naming the file and line, and leaves your edit in place to rewrite in general terms. Agreed answers of other chunks are now from another spec; the command names them.

The toy has one: `examples/toy/agree`, eight cases of the converter's arguments and what its rates command answers, each bundled as one JSON file. Its answer format fits what the toy's own program does for every case (`test_the_toy_s_own_program_gives_an_answer_in_the_format_for_every_case` in `examples/toy/tests/test_toy_agree.py`).

A scenario written by hand, outside the lane, goes past the readers: `validate` and `stubs` cannot see a wrong expected answer. On the second worked example one such test was wrong, and it held a ticket back for a whole round. Put the inputs of any test you would write by hand through the agreement lane as cases too. Where you cannot, begin its file with `# hand-written: <why>`; `airlock check` notes every scenario there that is neither written by the lane nor marked so ([Interfaces](interfaces.md#an-agreement-lane)).

Do not write a hidden reference implementation to check them against: it would be the program written once already, and a misreading shared by both would pass.

### How they are proved

A test that passes anything proves nothing. `airlock-harness stubs` shows that every scenario can fail before a passing build exists. It runs every scenario, written and generated, against five trivial programs, each standing for a lazy program a worker might write: one that does nothing (`exit-0`), one that refuses everything (`exit-1`), one that crashes (`exit-2-stderr`), one that echoes its input (`echo`) and one that answers `{}` (`empty-json`). A project can add stub builds of its own under `stubs` in the manifest ([Interfaces](interfaces.md#the-manifest-airlockyaml)).

What airlock checks:

```
uv run airlock-harness validate <hidden tests>
uv run airlock-harness stubs --holdouts <dir> [--seed N] [--seal]
uv run airlock-harness mutants --holdouts <dir> --good <dir> [--seed N] [--seal]
```

`validate` checks that the folder is well formed and every generator works. `stubs` needs no build at all, so it can be run as soon as the hidden tests are written. A ticket lane does not start until stubs have passed on its hidden tests as they are now: an agreement lane's `scenarios` stage runs them on what it writes, and after a hand edit `airlock stubs --lane NAME` runs them in a sandbox and records the pass ([Interfaces](interfaces.md#stubs-before-a-ticket-is-judged)). A reviewer of the hidden tests reads its `proved` list first: the criteria where every scenario failed on every stub. On the toy (`test_the_worked_toys_hidden_tests_fail_on_every_stub_or_are_allowed_to_pass` in `harness/tests/test_stubs.py` proves this):

```
"proved": ["AC-01", "AC-02", "AC-03", "AC-04", "AC-06"],
"error": false,
"ok": true
```

AC-05 is missing from that list because the toy's spec says only that a usage error exits 2 with some message on standard error, which is what `exit-2-stderr` does. Its four scenarios rightly pass that stub, so the toy's manifest allows it:

```yaml
may_pass:
  - {scenario: ac05-bad-amounts, stub: exit-2-stderr}
```

Use `may_pass` only when there is no better way. The better way is to check standard error too. When the spec decides the words of an error, check them. When it decides only that an error is printed, `stderr: {not_empty: true}` is the most a scenario can check, and that is enough to fail `exit-1`, which prints nothing. A generated scenario cannot have `may_pass`, since its id can change with the seed: if one passes a stub, fix the generator.

With `sabotage` set on a ticket lane, a passed attempt is also handed to saboteurs, workers each asked to break one of a few of its criteria in the smallest way; a change the hidden tests do not catch is reported as escaped, with its diff, as a weak test to strengthen through the agreement lane ([Sabotage before delivery](interfaces.md#sabotage-before-delivery)). Nothing it finds stops the ticket.

`mutants` needs `--good`, a built folder that passes, so it can be run once one exists (the toy has one). It checks that the good build meets every criterion and that each deliberately wrong build listed under `broken_builds` fails every criterion in its `must_fail`. `airlock-sandbox validate ... --mutants` does the same in sandboxes ([Interfaces](interfaces.md#commands)).

### How they are kept from the worker

They stay on the host and are copied only into the test sandbox, which has no network; no scenario's name, input or expected output crosses to a worker ([what crosses](how-it-works.md#what-crosses-to-the-worker)). Keep them out of the repository, and unpublished while in use: a worker that can search the web could find them.

### Tickets and gates

Every criterion a ticket's gate names must have hidden tests, or the ticket is refused at `intake`. A criterion is met only when every scenario under it passes, and scenarios are often shared between criteria, so a part of a program cannot be gated on its own. Give each program one ticket judged on every criterion ([the tickets](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-tickets)).

When a specification is split into several tickets, each one must forbid the later sections, not merely allow leaving them out. Write "Do not build the export command; the next ticket adds it", not "the export command may be left out". A worker builds the whole specification unless told not to, and then the next ticket has almost nothing left to do and the first pull request is larger than planned.

The first ticket's worker reads the whole specification, and so the ids of the criteria later tickets gate on. On a lane that must show no criterion id in its product, give every id a prefix no ordinary text uses, such as `AC-`, and list the prefix in the lane's `words`: then a commit holding any id is refused. For ids with no such prefix, set `criteria: all`, which needs a specification that names every id ([Leaving no trace of the tool](interfaces.md#leaving-no-trace-of-the-tool)). On a `body: plain` lane with `criteria` set, a ticket that names a criterion id is refused, so name the behaviour to build or leave out, not its criterion.

The hidden tests run every scenario, not only the gate's. When a run passes, `airlock report` says which criteria outside the gate the work also meets, for example `Outside its gate, this work also meets AC-09, AC-10.` A criterion is listed only when it has at least one scenario and every one passed (`test_a_passed_runs_report_lists_the_criteria_outside_its_gate_that_the_work_also_meets`, `test_a_criterion_with_a_failing_scenario_is_not_listed`, `test_a_criterion_with_no_scenarios_is_not_listed`). That is how you see whether a split held. A ticket is also judged on every criterion earlier tickets delivered, so each ticket's own `gate` names only what it adds, and work that breaks an earlier ticket's criteria does not pass: the hidden tests are a regression suite ([A ticket](interfaces.md#a-ticket)). When a criterion stops being part of the product, list it under `retired` in the manifest rather than leaving it out of later gates by hand; a criterion you judge yourself, such as how a page feels to play, goes under `by_person`. The line is for you alone: the worker is told only the gate's verdicts, and the pull request body does not change (`test_nothing_outside_the_gate_reaches_the_worker`, `test_a_plain_merge_request_body_names_no_criterion_outside_the_gate`). It never fails a run.

## The build script and the two images

The repository holds a build command that leaves the program in one folder, and two image definitions: `images.dev` for the worker and the build, `images.run` for the tests. The built folder must stand alone: the test sandbox holds it, the run image and nothing else. [The project contract](project-contract.md) sets out each rule; the worker is told them too.

The host builds both images from the base branch. A worker's change to one takes effect only once merged and built, so a tool the ticket asks for, such as a linter, must be in the dev image before the run.

## Code the next person can change

Hidden tests say nothing about whether the code can be read. Three things do, in this order.

**The project's own check script**, run by its CI, which is part of the gate. airlock names no language and runs no such tool itself. A check script should hold, as far as the language has a tool for it:

- lint and formatting;
- types, set to strict;
- a limit on how complex one function may be;
- unused code, both unused names inside a file and exports that nothing uses, which many linters do not look for;
- copied code.

Name the script, the build and the tools' settings under `protected`, so that a worker cannot loosen them.

**A file of guidelines** in the repository, named in `quality.guidelines`: what finished code should look like, for the things that need judgement and no tool can check. Keep it short, and let each rule say which real problem it would have prevented. When you have acted on the same kind of review finding twice, it is worth a rule. The file is on the base branch, every worker is told to follow it, and none may change it. It is not the `lessons` file: lessons say how to go about the work.

**A length limit and a reviewer**, `quality.size` and `quality.review` ([Quality, for what tests cannot see](interfaces.md#quality-for-what-tests-cannot-see)). Try a limit on the project's past changes before you set it. A finding of a high or medium risk goes back to the worker, and a ticket with one still open when its attempts or money run out comes back to you as a draft; to see what a reviewer says before it may do that, start with `send_back: none`.

## Repository guidelines

Today a project's guidelines reach the worker only through the ticket. Say them there: what to ignore, which linter, formatter and type checker to run, the layout, the style. The ticket decides only what the tests cannot see. A ticket whose whole body was one line passed all 185 hidden scenarios, and lost the linter, the type checker and the worker's own 65 tests that the fuller ticket had asked for ([the tickets](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-tickets)).

## Reviewing a pull request

A pull request means the hidden tests passed, not that the code is good. Read it for what tests cannot judge: the code itself, and the worker's summary, whose unclear points are questions for you even when the run passed. airlock never merges. [Operating airlock](operating.md#reading-a-pull-request-airlock-opened) explains each part of the body.

## Giving feedback

When a run is handed back, or a passed one needs a change (tests cover that case; no real run has yet), answer in the specification first, where every later worker will read it. Then write a short file that points at the change, and give it to the run:

```
uv run airlock feedback --lanes <lane file> <RUN> answer.md
```

The run carries on in a new round, on the same branch and pull request, with the lane's iterations again; the cost limit counts across rounds. The file, UTF-8 text of at most 16,000 bytes, crosses to the worker as written: never quote a hidden test in it. It is refused while the run is going, once the pull request is merged or closed, if the branch has commits airlock did not make, or when the cost limit is spent.

The wait is the cost. Once the owner had made the specification exact, the last fix in the experiment took 28 seconds ([the experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)).

## Planned

Next steps in [the roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md); none is built.

- **Guidelines supplied by the project**, which the contract tells the worker to follow, with an optional lint stage in the graph to check them.
- **Feedback from an issue tracker**: today it is a file.
- **A worker that can stop and say the specification does not decide something**, in place of guessing.

## The cost found so far: the hidden tests are the work

In the worked example, the model work for both programs cost $0.93. The hidden tests took from 6 to 8 December to write, and the model cost of writing them was not recorded, so it is in no figure here ([what to settle first](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#for-production-use-what-to-settle-first)). Start a project where acceptance tests can be written by someone who will not show them to the worker, and budget for that work first.
