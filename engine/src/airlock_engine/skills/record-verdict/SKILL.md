---
name: airlock-record-verdict
description: Use when the owner of an airlock project gives, in words, a verdict on a criterion only a person can judge (listed under by_person), such as how the product plays; records it in the ledger with `airlock judged`.
---

# Record a person's verdict on a by-person criterion

Some criteria cannot be tested by a program: the hidden tests' manifest lists them under `by_person`. Only the owner judges them, often in passing ("seems to play alright"). airlock keeps the owner's verdict in its ledger so reports can say where each one stands. You record what the owner said. You never judge the criterion yourself.

## 1. Know what was judged

- Read `by_person` in the lane's hidden-tests manifest (`airlock.yaml`). Only those criteria take a verdict.
- Work out which criterion the owner's words are about. If it is not clear, ask. If they gave no verdict, record nothing.
- Work out what they judged: normally the base branch as it is now. If they played or looked at an older build, find its commit and use `--commit`.

## 2. Read it back

Before recording, tell the owner in one or two lines what you will record, for example:

> I'll record AC-24 as met on main at ed317f1: "seems to play alright". Say if that's wrong.

- `met` when they say it works, plays well, or is good enough; `not_met` when they say it does not.
- If their words could be either (for example "it kinda works"), ask which they mean.
- The line is their own words, shortened to one line if needed, never yours.

## 3. Record it

```
airlock judged --lane NAME AC-24 met "seems to play alright"
airlock judged --lane NAME AC-24 not_met "not much fun" --commit 8230df1
```

A verdict counts for the lane you name only. When another lane builds the same repository and the owner says the verdict covers it too, add `--also-lane OTHER`. Never add it on your own judgement: ask if another such lane lists the criterion under `by_person`.

The command refuses a criterion that is not under `by_person`. It runs nothing and calls no model. Then tell the owner what was recorded, with the run id it printed.

A not-met verdict stops nothing: reports show it on every passed run until a later verdict says met. A verdict is old as soon as the base branch has moved past the commit it was judged on, and reports then say to judge it again.
