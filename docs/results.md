# What stood out

What building airlock's worked example showed, with every figure linked to the run or page it comes from. The words used here (worker, scenario, repair loop, iteration, handed back, round) are explained in [How airlock works, and why](how-it-works.md).

## The question

Can a worker in a sandbox build real software against tests it never sees? What does it cost? And what does a person still have to do?

airlock was tried on a worked example: two command-line programs, one in Rust and one in Python, built to one written specification. The Rust program issues signed files; the Python program checks them. The specification, the two programs and their merged pull requests are listed in [the notebook's README](https://github.com/floyda/airlock-lab#the-repositories), and every run, figure and review is in [the notebook](https://github.com/floyda/airlock-lab).

## Six learnings

- **The specification did the work.** A ticket whose whole body was one line passed all 185 hidden scenarios, on Sonnet 5.5 and on Haiku 5.5 alike. Neither the wording nor the model changed whether the code was right; the ticket changed only what tests cannot see, such as a linter, a type checker and the worker's own 65 tests. [The tickets](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-tickets)
- **The cost is the hidden tests, not the model.** The model work for both programs cost $0.93. The hidden tests took from 6 to 8 December to write, by models directed by one person: Fable 5 wrote each case and Opus 5.5 worked out its expected result again without seeing the first answer ([the plan](https://github.com/floyda/airlock-lab/blob/main/docs/plans/2026-12-06-piece5a-holdouts-plan.md)). What those models cost was not recorded, and is in no figure here. [What to settle first](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#for-production-use-what-to-settle-first)
- **Nothing failed, so the repair loop went untested.** Every run on the real specification passed at its first iteration. The loop was only exercised once a copy of the specification was made ambiguous on purpose, with six exact statements blurred. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A worker told only which criteria fail, and by how many scenarios, can still say what is unclear.** Of the six blurred statements it settled four alone. Both times it was handed back to a person, its account of what was unclear named the real gap. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **An unclear specification costs the wait for its owner, not the rework.** Once the specification was right, the fix took 28 seconds. The run took 217 minutes from start to end, for about 26 minutes of work. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A smaller model was not cheaper.** On the same one-line ticket, Haiku 5.5 took 40 model turns to Sonnet 5.5's 11, and cost $0.42 against $0.28. It is one run. [The runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

## The runs

Every run of the worked example, all on 8 December, on Sonnet 5.5 unless named. Costs are Claude Code's own figure at API prices. [The full table](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

| Run | What was built | Result | Iterations | Time | Cost |
|---|---|---|---|---|---|
| V-001-1 | The Python program, from the first of three tickets, judged on one criterion | 184 of 185 hidden scenarios; passed, closed unmerged | 1 | 3 min 36 s | $0.37 |
| V-100-1 | The Python program, from one full ticket | 185 of 185; merged | 1 | 4 min 37 s | $0.41 |
| I-100-1 | The Rust program, from one full ticket | 105 of 105; merged | 1 | 5 min 09 s | $0.52 |
| system-1 | Both programs together, with no model: files the Rust program signed, checked by the Python program | 206 of 206 | 1 | 5 min 17 s | $0.00 |
| T-001-1 | The Python program, from a one-line ticket | 185 of 185 | 1 | 3 min 03 s | $0.28 |
| H-001-1 | The same, on Haiku 5.5 | 185 of 185 | 1 | 7 min 44 s | $0.42 |
| G-001-1 | The Python program, from the ambiguous specification, before airlock was changed | Failed: attempts used up, 181 of 185 at best; no pull request | 6 | 13 min 57 s | $1.57 |
| G-001-2 | The same, after airlock was changed | 185 of 185, after the owner answered twice | 12 | about 26 min of work | $1.88 |

The first ticket was closed because a product could not be gated part by part: its worker wrote the whole program anyway, and each product was then built from one ticket judged on every criterion. The failed run is why airlock now hands a stuck run back to a person and takes the owner's feedback on the same run.

## What is not proven

- **The repair loop on the real specification.** Every such run passed first time; on this example the loop is proven on the ambiguous copy only. A second worked example went through a real repair round on 13 December ([its write-up](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-13-second-worked-example.md)).
- **Feedback on a run that had passed**, such as a review comment, on real GitHub. Tests cover it; no real run has.
- **More than one ticket in flight.** Two pull requests in review at once from separate queues, or a ticket waiting behind a handed-back draft.
- **That a smaller model is never cheaper.** One run says it was not; it is one run.

The full list, and what to settle before production use: [Not proven](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#not-proven).

## The scenario files are private for now

No scenario file is public: the hidden tests' scenario files and their expected results stay private while the worked example is in use, and will be published, frozen and dated, when it is retired. What is public is [the plan they were built from](https://github.com/floyda/airlock-lab/blob/main/docs/plans/2026-12-06-piece5a-holdouts-plan.md), with the builder's code; the brief given to the writer of the cases, which says what kinds of case each criterion must have, is private too. A run against tests a worker could find proves nothing. Meanwhile the method can be checked: every expected result is derived twice, by two readers (two models, directed by one person) who cannot see each other's answer ([the hidden tests' design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-05-piece5a-holdouts-design.md)), and the notebook records 280 cases agreed that way (a case is the source a scenario is generated from) and the first two test folders, one for each program, shown to fail on six deliberately trivial builds ([the roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md#pieces-in-order)); the joint folder came later. The runs above were made before the example's code was public; a later run, by a worker that can search the web, could find the finished code or the plan, and would not be a clean test.
