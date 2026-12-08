# What stood out

What building airlock's worked example showed, with every figure linked to the run or page it comes from. The words used here (worker, scenario, repair loop, iteration, handed back, round) are explained in [How airlock works, and why](how-it-works.md).

## The question

Can a worker in a sandbox build real software against tests it never sees? What does it cost? And what does a person still have to do?

airlock was tried on a worked example: two command-line programs, one in Rust and one in Python, built to one written specification. The first signs and the second checks what it signed. Every run, figure and review is in [the project's notebook](https://github.com/floyda/airlock-lab).

## Six learnings

- **The specification did the work.** A ticket whose whole body was one line passed all 185 hidden scenarios, on Sonnet 5.5 and on Haiku 5.5 alike. Neither the wording nor the model changed whether the code was right; the ticket changed only what tests cannot see, such as a linter, a type checker and the worker's own 65 tests. [The tickets](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-tickets)
- **The cost is the hidden tests, not the model.** The model work for both programs cost $0.93. The hidden tests took from 6 to 8 December to write. [What to settle first](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#for-production-use-what-to-settle-first)
- **Nothing failed, so the repair loop went untested.** Every run on the real specification passed at its first iteration. The loop was only exercised once a copy of the specification was made ambiguous on purpose, with six exact statements blurred. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A worker told only which criteria fail, and by how many scenarios, can still say what is unclear.** Of the six blurred statements it settled four alone. Both times it was handed back to a person, its account of what was unclear named the real gap. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **An unclear specification costs the wait for its owner, not the rework.** Once the specification was right, the fix took 28 seconds. The run took 217 minutes from start to end, for about 26 minutes of work. [The experiment](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-experiment-an-ambiguous-specification)
- **A smaller model was not cheaper.** On the same one-line ticket, Haiku 5.5 took 40 model turns to Sonnet 5.5's 11, and cost $0.42 against $0.28. It is one run. [The runs](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

## The runs

The runs behind them, all on 8 December, on Sonnet 5.5 unless named. Costs are Claude Code's own figure at API prices. [The full table](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#the-runs)

| What was built | Result | Iterations | Time | Cost |
|---|---|---|---|---|
| The Python program, from a full ticket | 185 of 185 hidden scenarios; merged | 1 | 4 min 37 s | $0.41 |
| The Rust program, from a full ticket | 105 of 105; merged | 1 | 5 min 09 s | $0.52 |
| Both together, with no model: what one signs, the other checks | 206 of 206 | 1 | 5 min 17 s | $0.00 |
| The Python program, from a one-line ticket | 185 of 185 | 1 | 3 min 03 s | $0.28 |
| The same, on Haiku 5.5 | 185 of 185 | 1 | 7 min 44 s | $0.42 |
| The Python program, from the ambiguous specification, after airlock was changed | 185 of 185, after the owner answered twice | 12 | about 26 min of work | $1.88 |

## What is not proven

- **The repair loop on the real specification.** Every such run passed first time; the loop is proven on the ambiguous copy only.
- **Feedback on a run that had passed**, such as a review comment, on real GitHub. Tests cover it; no real run has.
- **More than one ticket in flight.** Two pull requests in review at once from separate queues, or a ticket waiting behind a handed-back draft.
- **That a smaller model is never cheaper.** One run says it was not; it is one run.

The full list, and what to settle before production use: [Not proven](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-08-piece5-licence-demo.md#not-proven).

## The hidden tests are private for now

No test is public: the tests themselves, their inputs and their expected results stay private while the worked example is in use, and will be published, frozen and dated, when it is retired. A run against tests a worker could find proves nothing. Meanwhile the method can be checked: every expected result is derived twice, by two readers who cannot see each other's answer ([the hidden tests' design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-05-piece5a-holdouts-design.md)), and the notebook records 280 cases agreed that way and the first two test folders shown to fail on six deliberately trivial builds ([the roadmap](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md)). The runs above were made before the example's code was public; a later run, by a worker that can search the web, could find the finished code and would not be a clean test.
