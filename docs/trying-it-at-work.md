# Trying it at work

For a colleague deciding whether to try airlock on real work: what it needs from a team, what it cost on the worked example, what to settle before a trial, and what is not yet proven.

The words used here (worker, sandbox, hidden tests, scenario, handed back, round) are explained in [How airlock works, and why](how-it-works.md). Every figure below comes from the [worked example's findings](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md): two command-line programs, one in Rust and one in Python, built to one specification on 8 December 2026.

## What it needs from a team

- **A specification exact enough to test.** Acceptance criteria, each with an id, that two people could implement without talking. On the worked example this mattered more than anything else: a ticket whose whole body was one line passed every hidden scenario, because the specification carried the detail.
- **Someone to write the hidden tests who is not the worker's operator.** The tests are worth something only while the worker cannot see them. The operator writes the tickets and the feedback the worker reads, so the tests are best written by someone else, kept out of the repository, and read only by the test sandbox. Their format is in [Interfaces](interfaces.md#a-hidden-tests-folder).
- **A repository**, on GitHub, on GitLab (gitlab.com or an instance of your own, through `glab`) or as a local bare repository, with a build that runs from one command and needs nothing from the network but named package hosts. What a project must provide is one page: [What a project provides](project-contract.md).
- **A reviewer for every pull request.** airlock never merges. A run that passes opens a pull request; one that does not is handed back as a draft that says what the worker found unclear. Someone who owns the specification answers it.
- **One Mac** with OpenShell, Docker, Python 3.14 with `uv`, and a Claude subscription or API key. Nothing else has been tried, and airlock is not packaged for installation.

Tickets are Markdown files in a folder, and pull requests go to GitHub, GitLab or a local repository. On GitLab, pushes start no pipeline, but opening a merge request starts the project's own merge-request pipeline if it has one, and it runs the worker's scripts on the instance's runners: decide first whether that is acceptable ([pipelines on GitLab](interfaces.md#pipelines-on-gitlab)). Jira and a lane where a person approves each merge are planned, not built.

## What it cost here

| What | Figure |
|---|---|
| The Python program: 15 criteria, from one ticket | 185 of 185 hidden scenarios; 4 min 37 s; $0.41 |
| The Rust program: 7 criteria, from one ticket | 105 of 105; 5 min 09 s; $0.52 |
| Model work for both programs | $0.93 |
| A build in its sandbox, nothing cached | 4 to 5 seconds (Python); 12 to 14 seconds (Rust) |
| Running the hidden tests | about 75 seconds for 185 scenarios; 47 for 105 |
| Writing the hidden tests | from 6 to 8 December, elapsed; 280 cases, each agreed by two readers working apart |
| A run on a specification made ambiguous on purpose | 185 of 185 after the owner answered twice; about 26 minutes of work, 217 minutes from start to end; $1.88 |

Costs are Claude Code's own figure at API prices; the runs were made on a subscription. The hidden tests were written by models, directed by one person: the two readers were models, the second on a different model from the first ([how expected outcomes are agreed](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-05-piece5a-holdouts-design.md#how-expected-outcomes-are-agreed)). The model cost of writing them, and the person's hours, were not recorded, and are in no figure here. The model work of building is the cheap part. The hidden tests took days, the building took minutes, and on the ambiguous run most of the time was spent waiting for the specification's owner.

## What to settle first

From the findings' [what to settle first](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#for-production-use-what-to-settle-first):

1. **Repository guidelines.** A project should supply what to ignore, its linter, formatter and type-checker settings and its style, and the worker should be told to follow them. Today they come from the ticket or not at all; the worked example's one-line ticket produced correct code with none of them.
2. **Where feedback comes from.** `airlock feedback` takes a file. A comment on a Jira ticket or a merge request has to become that file by hand.
3. **A worker that cannot decide something should be able to stop and say so.** On the ambiguous run, the first round ended stuck and was handed back. In the second round the worker named the last gap and then guessed instead; each guess was a commit, so the stuck rule did not fire and the round used every iteration.
4. **The hidden tests are the set-up cost.** Start where acceptance tests can be written by someone who will not show them to the worker, and budget for that work first.
5. **If the optional spend meter is used, it reports a code change after every merge** when there has been none. Reinstalling it clears the report; that is the owner's call. See [the spend meter](meter.md).

## What is not proven

- **The repair loop on a real specification.** Every run on the worked example's real specification passed at its first iteration. The loop was exercised only on a copy made ambiguous on purpose ([the experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)).
- **Feedback on a run that had passed**, such as a review comment, on real GitHub. Tests cover it; no real run has.
- **A cost stop handed back**, outside tests.
- **More than one ticket in flight**: two pull requests in review at once from separate queues of tickets, or a ticket waiting behind a handed-back draft.
- **A worker's own change to its image**, built after its merge.
- **A program that runs as a long-lived service** under test, and a stage that judges code by reading it. Neither is built.
- **That a smaller model is never cheaper.** On one run, Haiku 5.5 cost $0.42 to Sonnet 5.5's $0.28 on the same ticket. It is one run.
- **A self-hosted GitLab.** The toy ticket, a handed-back draft and `airlock feedback` ran on gitlab.com; an instance of a team's own, an older GitLab and a pipeline whose jobs really execute have not been tried. The first run at work is the first proof.
- **That a real model cannot get out of its sandbox.** Every attack in the tests is scripted. What is claimed, and what is not, is in [The clean room](clean-room.md).

The full list is the findings' [Not proven](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#not-proven).

## A first trial

- **One small component with a written contract**: a command-line tool, a library behind a command, a parser or a format. Something whose correct behaviour can be stated as inputs and expected outputs.
- **Write the hidden tests first**, by someone other than the operator, and prove them before any run: a test that passes anything proves nothing. `airlock-harness stubs` shows that every scenario fails on trivial stub programs, or is allowed to pass one, before any product exists. Once a passing build exists, `airlock-harness mutants` checks that each deliberately wrong build fails every criterion it must ([Your project](your-project.md)).
- **Keep the specification outside the product's repository**, as airlock expects, and let its owner answer each hand-back in it.
- **Turn web search off** (`web_search: false` in the lane) if the component's code, or something like it, is public: a worker that searches could find it, and the run would no longer test the specification.
- **Record the time spent writing the hidden tests beside the model's cost.** On the worked example it was the larger by far, and it is the figure a decision to adopt turns on.

Running it is in [Getting started](getting-started.md) and [Operating airlock](operating.md); bringing a project is in [Your project](your-project.md).
