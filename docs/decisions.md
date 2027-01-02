# Decisions

For a contributor, or anyone judging the design: the eighteen decisions that shape airlock, each with what was chosen and why. **Turned down** names an option the notebook records as set aside; **Instead of** names the plain alternative where the notebook records none.

The words used here are explained in [How airlock works, and why](how-it-works.md). Each decision links to the notebook page behind it.

## 1. Tests the worker never sees

- **Chosen:** a project's acceptance tests stay on the host and run in a sandbox the worker cannot reach.
- **Instead of:** judging the work by tests the worker can read.
- **Why:** it is the premise of the brief airlock began from: correctness judged by tests the builder never sees. A criterion a worker cannot meet from its wording alone is then a fault in the specification, for its owner.
- [The original brief](https://github.com/floyda/airlock-lab/blob/main/docs/FACTORY_HANDOFF.md#the-goal)

## 2. A fixed graph, not an agent choosing its next step

- **Chosen:** a ticket's path is a small graph declared in the lane file: stages in order, one loop, and one choice on how the loop ended.
- **Turned down:** forking zeroshot, an existing open-source engine that runs agents through a declared graph; its ideas were borrowed instead ([the study of it](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-04-zeroshot-study.md)).
- **Why:** a different lane can run a different flow with no change to the runner. It is also true of the code that a worker can neither add a step nor raise a limit, and that every run records a hash of the graph it ran.
- [The engine design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-04-piece3-engine-design.md#decisions-made-while-designing)

## 3. One module for every word a worker is given

- **Chosen:** `crossing.py` builds all text for a worker, and its opening comment is the whole list of what may cross.
- **Instead of:** each stage writing its own part of the prompt.
- **Why:** what can reach a worker is then one list, which a reviewer can read and a test can hold: it fails if any other module builds a prompt.
- [What may cross to a worker](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-04-piece3-engine-design.md#what-may-cross-to-a-worker)

## 4. Counts cross, test content never does

- **Chosen:** for each criterion not met, the worker is told how many of its scenarios fail out of how many, and the total, now and after the attempt before.
- **Turned down:** "met" or "not met" alone, the first rule; and anything of a scenario: its name, input or expected output.
- **Why:** with verdicts alone a worker could not see progress, and one misreading showed as several unmet criteria, since criteria share scenarios. Counts give away how many checks there are and whether a change moved them; no test. A widening of the clean room, made on purpose.
- [Counts cross to the worker](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-08-airlock-feedback-loop-fixes-design.md#fix-1-counts-cross-to-the-worker)

## 5. The host never runs what a worker wrote

- **Chosen:** a worker's commits leave its sandbox as one bundle, fetched into the host's own repository, then built in one sandbox and tested in another. Only the host pushes.
- **Turned down:** copying the worker's `.git` folder out to the host, the rule before 7 December; and a worker that pushes with a deploy key, as first briefed.
- **Why:** a review showed that git, run on the host in a folder a worker wrote, could be made to run a command there. A worker that pushes needs a write key, and GitHub's free plan cannot stop that key pushing to the base branch.
- [What the reviews found](https://github.com/floyda/airlock-lab/blob/main/docs/spikes/2026-12-07-piece4-hardening-proof.md#what-the-reviews-found-and-what-was-fixed); for the write key, [the engine design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-04-piece3-engine-design.md#decisions-made-while-designing)

## 6. The specification is handed over from the host

- **Chosen:** the specification is a folder on the host, outside the product's repository, copied into each worker's sandbox. Each run records its hash. A folder that holds, or sits inside, anything a worker may not see is refused.
- **Turned down:** a copy of the specification kept in the product's repository.
- **Why:** a worker's commit could otherwise change the rules of later runs. In real use the specification is a contract shared beyond one repository, and its owner is not the worker.
- [Changed during the build](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-07-piece5-licence-demo-design.md#changed-during-the-build)

## 7. Images named by their content, read from the base branch

- **Chosen:** the host builds a lane's two images from definitions on the base branch, with no build context. Each is named by a hash of its definition, the base image and the harness, and gets its name only once the harness inside has been checked.
- **Turned down:** images named by lane, as first designed.
- **Why:** a worker cannot change where its own work is built or judged; a change it proposes takes effect once a person merges it. Two lanes with one definition share an image, and a stale one is found before a run starts.
- [Two images per lane](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-07-piece5-licence-demo-design.md#2-two-images-per-lane)

## 8. A run that cannot pass is handed back to a person

- **Chosen:** a run that is stuck, out of iterations or over its cost limit opens a draft pull request marked `[not passing]`, with the counts, their trend and what the worker found unclear. airlock never merges.
- **Turned down:** ending such a run as a plain failure with no pull request, as it first did.
- **Why:** the first run sent back ended that way, and nothing told the operator that a person was needed or that the specification was the likely cause.
- [A run that is exhausted or stuck is handed back](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-08-airlock-feedback-loop-fixes-design.md#fix-3-a-run-that-is-exhausted-or-stuck-is-handed-back-to-a-person)

## 9. Feedback goes to the run, the answer into the specification

- **Chosen:** `airlock feedback RUN FILE` carries the same run on in a new round, on its branch and pull request. The answer goes into the specification; the feedback points at it.
- **Turned down:** a new ticket for each answer.
- **Why:** a ticket starts from the base branch, so handed-back work had to be merged while failing or thrown away. An answer kept in the specification is read by every later worker, not only this one.
- [Feedback on a run](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-08-airlock-feedback-on-a-run-design.md#why)

## 10. The tool stays generic

- **Chosen:** airlock names no project it builds, and its rules for a project name no language or toolchain. Its machinery was proven on a small example of its own first, and every change the worked example then forced was recorded as a finding. `tools/check_generic.py` keeps it so.
- **Turned down:** building airlock and its first real project together.
- **Why:** a tool shaped around its first project is tuned to it, and what it needs from any project stays unstated. Here that is one generated page, [What a project provides](project-contract.md).
- [The harness and sandboxes design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-03-piece2-harness-sandboxes-design.md#decisions-made-while-designing)

## 11. Expected results are agreed by readers in a lane, compared by one fixed rule on the host

- **Chosen:** an agreement lane gives each chunk of case inputs, with the spec and an answer format, to two or more readers in turn, each in a sandbox of its own with web search off. The host parses every answer strictly and compares the values by one rule for every project: equal as JSON. Case inputs cross to readers, never expected results, and a reader is never a build worker.
- **Turned down:** a comparer supplied by the project; readers that run at the same time; giving readers the owner's feedback or which cases disagreed.
- **Why:** a project's comparer would run the project's code over what readers wrote, on the host. Readers in turn are seen by the cost limit as worker stages are. A reader told which cases disagreed, or what the owner said about them, is led to an answer, and agreement then proves less.
- [The agreement lane design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-agreement-lane-design.md#comparing)
- **Added on 16 December 2026:** a case may be as large as the lane's `case_kb` (64 KB unless set, up to 1 MB), and a chunk's cases together at most `chunk_kb` (384 KB unless set, about half a 200,000-token context). The old fixed 64 KB a case guarded nothing real, while a chunk could hold 64 MB; what a reader must hold in its context is the real limit. A worker handed cases gets one more turn for each 32 KB, since it reads a large file in parts. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-14-airlock-larger-agreement-cases-design.md)
- **Changed on 23 December 2026:** a round's readers now work side by side, at most two at once. They ran in turn so that the cost limit could see them. Now each watches the run's whole spend, its own and the other's, and the meter tells their sandboxes apart. What a reader is given has not changed. At most two, because an owner's machine holds two sandboxes with ease and not many more. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-22-airlock-faster-agreement-design.md)

## 12. Agreed answers become hidden tests in the lane, by a template, with no model

- **Chosen:** an agreement lane may end with a `scenarios` stage that writes each agreed chunk's scenarios into a hidden-tests folder, from a template the owner writes once, on the host. Each scenario names the spec it came from, and no ticket or joint run starts on scenarios from two specs.
- **Turned down:** a separate command for it; a model writing the scenarios; leaving the step to the project.
- **Why:** turning answers into scenarios is mechanical, and done by hand it was the slow, unwatched step the lane was meant to remove. A template applied the same way every time needs no model, so nothing new crosses. It is the one place airlock writes into hidden tests, and only files it can recognise as its own.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-12-airlock-scenarios-from-answers-design.md)

## 13. A handed-back round is explained to the owner by one more model, which never picks an answer

- **Chosen:** an agreement lane may end a handed-back round with an `explain` stage: one model, in a fresh sandbox, given the specification and the cases that did not agree with each reader's answer by number, writing a report for the owner that groups the cases by cause and sets out each reading. It never says which reading is right. The report stays on the host. The owner's own steps with Claude beside them ship as skills inside airlock, installed by `airlock skills install`.
- **Turned down:** running the explainer as `claude -p` on the host (the readers' answers are text a model wrote, and on the host a model reading them would sit beside the owner's files and credentials); an explainer that suggests the fix or the answer (it would steer the specification, and so the hidden tests, towards one model's reading); showing the report in an export or a notification; skills kept in the owner's own account, or installed into a repository a lane builds.
- **Why:** finding the sentence that let two readers differ is mechanical enough to hand to a model once, but choosing what it should say is the owner's: two independent readers are there to stop one model's reading becoming the expected result. The readers' answers reaching a model widened what crosses, and the owner agreed to it by name.
- **Added on 23 December 2026:** a skill, `review-spec`, gives the owner quick feedback on the quality of a specification. It was meant to find five of six rules taken out of a copy, and found three of six in each of two tries, the second after a rewrite that asked for a stricter method. The owner kept it as what it is: feedback a person asks for, never meant to catch everything or to stand in for the readers. It is a skill the owner runs and not a stage in every run: what it finds needs the owner before a run could go on, and most of its worth is just after an edit. It never sees the cases, the answers or the hidden tests, so it cannot shape the specification to fit them. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-23-airlock-less-wasted-work-design.md#3-review-a-specification-before-paying-for-readers)
- **Added on 2 January 2027:** a skill, `operate`, takes the owner through a whole project and uses the other skills for their steps. Until then no skill started a paid run. This one does, after the owner's yes to a sum and never past it, because a guide that stops at every command is no guide. airlock has no limit for a whole project, so the skill adds up the spending itself before each run, and each run still has airlock's own limit. The owner allows one sum for the whole job, and the skill stops early when a run costs far more than it expected. It never merges: a person's review still comes before that. It does not write the test cases: it writes the tickets that a worker reads, and whoever knows a hidden test can let it slip. The lane's `writer` does ([section 40](#40-a-model-in-a-sandbox-of-its-own-writes-the-test-inputs)). It first asked its questions one at a time. In its first trial the owner had had enough at the fourth, so it now asks them in one list, each with what it suggests, and the owner may leave it the ones they do not mind about. What nobody has handed over stays the owner's.
- [The explainer's design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-12-airlock-agreement-explainer-design.md), [the skills' design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-12-airlock-skills-design.md)

## 14. Feedback on an agreement run becomes part of the specification

- **Chosen:** after a hand-back the owner edits the specification, and `airlock feedback` commits that edit with a dated note in `CLARIFICATIONS.md`, in the spec's own checkout, then both readers read the spec again. Nothing is pushed.
- **Turned down:** keeping the note on file only, which made round 2 a plain re-run; handing the note to the readers as the owner's words.
- **Why:** both worked examples gave feedback that never reached a reader, so round 2 changed nothing. Words a reader is given but a worker is not would let a hidden test rest on something no worker reads. As part of the specification, the same words reach readers and workers alike, and nothing new crosses.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-13-airlock-agreement-feedback-as-spec-design.md)
- **Added on 14 December 2026:** feedback is refused when the note or the edit quotes a case's input word for word, by a plain substring search over every case of the lane, at least `quote_min` characters long, leaving out what the specification already held. A prefix the owner chooses fits criterion ids, not case inputs, which must look like real input. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-14-airlock-feedback-quotes-a-case-design.md)

## 15. The project's own CI is part of the repair loop, and airlock starts nothing on it

- **Chosen:** with `pipelines: gate`, an attempt that meets every hidden criterion is tried on the project's own CI before it is delivered: on GitLab, airlock runs the project's pipeline on the ticket's branch; on GitHub, it waits for the runs the push started and judges them. A red one sends the worker round again with each failed job's name, its stage or workflow and failed step, and the tail of its log, cleaned and capped. The repository's own workflows decide what runs; the lane lists none.
- **Instead of:** running the project's CI once, on a pass, without reading its result, which is still GitLab's default (`on_pass`). **Turned down:** a list of workflows in the lane file. Check runs from other apps are left out for now.
- **Why:** a change could meet every hidden criterion and still fail the project's linter, type checker or own tests, and the owner then copied each failure into feedback by hand: a round and a person for a mechanical repair. A CI log may cross because the hidden tests never leave the host, so nothing of them can be in it. The owner chose what crosses, on 11 December for GitLab and 12 December for GitHub.
- [The pipeline gate design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-pipeline-gate-design.md), [the GitHub gate design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-github-pipeline-gate-design.md#decided)
- **Changed on 18 December 2026:** `gate` is the default for a GitHub or GitLab lane that leaves `pipelines` out, and `airlock init` writes it; a repository with no CI says `ignore` on GitHub, or a GitLab value. The owner chose this on 16 December: both worked examples were covered only because their owner knew to choose `gate`. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-16-airlock-project-ci-by-default-design.md)

## 16. What leaves the host about a run is a fixed list of fields, built in one module

- **Chosen:** `view.py` names every field a notification, an export or the live dashboard may hold, as `crossing.py` names every word a worker is given. A notification goes to a program the owner names, which does its own sending. An export is one file. The dashboard answers only on this machine and only reads.
- **Instead of:** copying the ledger's events out whole; airlock posting to chat tools or trackers itself; a dashboard that can start, stop or give feedback to a run.
- **Why:** a stopped run mostly waits for a person who does not know they are needed, and a run is easier to judge when it can be watched. But each of these is a way out of the host, so each gets the rule the worker's side has: one list a reviewer can read and a test can hold. Of the hidden tests, none of them holds more than a worker already sees.
- [The run notifications design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-run-notifications-design.md#what-leaves-the-host), [the run viewer design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-run-viewer-design.md#the-clean-room-for-what-leaves-the-host)

## 17. A lane can leave no trace of the tool in the product

- **Chosen:** a lane's `footprint` setting builds images from the host, names branches by a template, writes a plain pull request body, and refuses a commit that holds words the lane lists, such as the tool's name or the criterion ids. The worker's Claude Code adds no `Co-Authored-By` trailer.
- **Instead of:** airlock's name, its terms and its image definitions in every repository and pull request it touches.
- **Why:** a team trying airlock on a real product may stop, and the repository and its merge requests should then read as if a person had made them.
- [The footprint design](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-11-airlock-footprint-design.md)

## 18. After a spec edit, only the cases the change could alter are agreed again

- **Chosen:** with `recheck` set, one checker is handed the new specification, the change as a diff made on the host, and the chunk's case inputs, and lists the cases the change could alter. Only those are read again; the rest keep their agreed answers under the new spec hash. Every failure reads the whole chunk.
- **Turned down:** agreeing every chunk again after any edit, which cost one worked example about $5 of $7 in a day and led its operator to hold spec fixes back; handing the checker the old answers, which would let one model's reading of an old answer decide what is checked again.
- **Why:** feedback as a spec edit (14) makes edits frequent. The checker is told to list a case whenever unsure, so its mistakes fall on reading too much, and `--whole` is always there before a release.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-14-airlock-recheck-touched-cases-design.md)

## 19. A ticket is judged on what earlier tickets delivered, too

- **Chosen:** a run's gate is its ticket's own criteria and every criterion an earlier passed ticket of the same product was judged on, read from the ledger. Criteria that stop being judged are listed under `retired` in the manifest, and those a person judges under `by_person`; every other criterion must have hidden tests. A lane can turn it off with `carry: false`, and a ticket can leave carried criteria out for one run with a written reason.
- **Turned down:** listing every earlier criterion in each ticket's gate by hand, which both worked examples did and which the game's second and third tickets did not; `criteria: all`-style judging on everything, which an early ticket of a split specification can never pass.
- **Why:** without it a ticket that breaks earlier work still passes, and the hidden tests are not a regression suite. Andy agreed on 16 December 2026.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-16-airlock-carried-gate-design.md)

## 20. A commit can be judged with no worker, and is after every change to the hidden tests

- **Chosen:** `airlock judge` builds and tests the base branch, or a passed run's branch merged into it, in sandboxes with no model, on every criterion the lane has delivered. An agreement lane runs it on each ticket lane's base branch after its scenarios are written, unless told `judge: false`. It never mends, merges or pushes.
- **Turned down for now:** judging every open pull request after the scenarios stage (the owner, 18 December: "lets see how useful it is"); `list` says which ones need it.
- **Why:** the hidden tests judged a commit only at the moment a worker made it. After a spec change, or once the base branch moved, nothing said what now failed until the next paid ticket met it.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-16-airlock-judge-without-a-worker-design.md)

## 21. New hidden tests are tried against stubs before a ticket is judged on them

- **Chosen:** the agreement lane's `scenarios` stage runs `stubs` on what it wrote, in a test sandbox, and fails the run as `scenarios_weak` with the folder put back when a scenario passes a stub it may not. Each pass is recorded by the hidden tests' hash, and a ticket lane does not start without a record for its hidden tests as they are now; `airlock stubs` makes one after a hand edit.
- **Turned down:** a note instead of a refusal, and keeping weak scenarios with a report (the owner chose to block, 16 and 18 December).
- **Why:** stubs were run by hand, when someone remembered, and nothing said whether the tests a ticket was about to be judged on had ever been tried.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-16-airlock-stubs-for-new-hidden-tests-design.md)
- **Changed on 23 December 2026:** one `airlock run` tries the stubs, and judges the base branches, once: after its last pool, on all that its pools wrote. Every pool used to do both, on a folder the next pool was about to change. A weak test puts back everything the run wrote, since the hidden tests are proved as a whole; putting back only the weak test's chunk was turned down, as the stubs would then have to run again. The agreed answers stay, and the next run writes the scenarios from them again with nothing read. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-22-airlock-faster-agreement-design.md)
- **Changed on 24 December 2026:** after a spec edit the stubs wait until no chunk from an older spec is left in the hidden tests, whichever agreement lane it is on. No ticket could have used the tests before then, so nothing goes untried. Taking a weak scenario of an earlier lane out of the folder was turned down: a check could then pass without it. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-24-airlock-hidden-tests-side-by-side-design.md)

## 22. A sample of what recheck carries is read again

- **Chosen:** after the checker lists the cases a spec edit could alter, the host draws 10% of the others (at least 2; `sample` in `recheck` sets the share) and the readers read them with the listed ones, not told which is which. When one sampled answer differs from the one agreed before, the rest of the chunk is read in the same run.
- **Turned down:** handing the run back to the owner when the sample differs (the owner, 16 December: the answer is almost always "read it all").
- **Why:** what the checker left off its list was never looked at again, so a miss became a hidden test expecting the old reading, and nothing showed how often the checker was wrong.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-16-airlock-recheck-sample-design.md)

## 23. A ticket that fails only on carried hidden tests stops for the owner

- **Chosen:** scenarios written from answers `recheck` carried are marked. When every hidden test an attempt failed is marked, the run stops as `carried_suspect`, names the chunks to agree whole, and does not send the worker round. The worker is never told a test was carried.
- **Turned down:** carrying on with a warning (the owner, 18 December: it wastes money and invites the worker to fit a wrong answer); agreeing the chunks again by itself, for now.
- **Why:** a ticket that built the new spec correctly was sent round twice on one carried test the checker had missed, then handed back as stuck.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-18-airlock-carried-test-fails-design.md)

## 24. Split cases get a second look before a hand-back

- **Chosen:** with `relook`, when a round splits on no more than `max` cases, two fresh readers read only those; what they agree stands, and a case that splits again hands the chunk back. Two readers, not one, so a case is still agreed by two readers who agree with each other (the owner, 18 December).
- **Turned down:** one fresh reader that sides with one of the first two (three readers could outvote one, which agreement never allows).
- **Why:** a reader's slip and a real gap in the spec look the same from outside, and a slip handed back cost the owner a decision and a whole run of the chunk.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-18-airlock-second-look-design.md)

## 25. Saboteurs try to break a passed attempt before it is delivered

- **Chosen:** on a lane with `sabotage`, a stage before `deliver` asks a worker to break each of a few of the ticket's criteria in the smallest way, and the hidden tests must catch it. Caught, escaped or void is reported; nothing the saboteur writes is kept, and an escape never stops the ticket.
- **Turned down:** hand-written broken builds (they cover one way of being wrong and go stale with the spec); classic mutation tools (each knows one language, and they make changes nobody would make by mistake); refusing a lane with an unanswered escape (for now).
- **Why:** every ticket for a week was delivered, and nothing said whether the hidden tests could have caught a mistake. The owner agreed the prompt "as long as its only a report back and nothing is kept" (18 December).
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-18-airlock-saboteur-design.md)

## 26. A person's verdict on a by-person criterion is kept in the ledger

- **Chosen:** `airlock judged` records a verdict on a `by_person` criterion with its commit, who and when; reports give each one's latest verdict and say to judge it again once the base branch has moved. A shipped skill records the owner's words for them and reads back what it recorded.
- **Turned down:** making such a criterion part of a gate, or letting a not-met verdict stop a run: it is the owner's finding, for them to turn into a ticket.
- **Why:** verdicts given by playing the product lived only in a chat, so nothing said whether a criterion was ever met, on which commit, or how long ago.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-18-airlock-person-verdicts-design.md)

## 27. After a spec edit, every stale chunk is read in one pool

- **Chosen:** `airlock run --lane NAME` with no chunk named takes every stale and every never-agreed chunk as one run, and feedback reads the other chunks the edit made stale with the ones handed back. Each reader reads the specification once for all of them; each chunk is checked, compared, written and handed back on its own.
- **Turned down:** a separate command to agree every stale chunk (the owner, 18 December: another command that gets forgotten).
- **Why:** readers were 92% of a week's cost, and a reader's first job in every run is to read the whole specification, so a run that read two cases cost nearly as much as one that read twenty.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-18-airlock-pooled-reading-design.md)
- **Changed on 23 December 2026:** every chunk is checked first, and then the cases to read, from all of them, are shared among as few reader sessions as hold them, at most 300 cases each. A reader costs about the same for 20 cases as for 300, and the pools, counted by whole chunks, were handing readers about 30. Chunks sure to be read whole still take a run for each session, since one run's cost limit could not hold them all. Fewer sessions are also fewer looks at an unclear rule, so the report gives each session's size and cost, to be set against how often readers split. Turned down: more than two sandboxes at once. [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-22-airlock-faster-agreement-design.md)

## 28. Model sessions ask for the five-minute cache, and readers get only their tools and a reader image

- **Chosen:** every Claude Code session is passed `promptCacheTtl: 5m` (a lane may keep `cache: 1h`); readers, checkers and explainers are offered six tools by name and start from a reader image with a pinned JSON Schema library, built with the base; `airlock spend` breaks the week down by stage and model, from output tokens and a `session_finished` event now in the ledger.
- **Turned down:** a line in the reader's prompt about checking answers (the owner, 19 December: no guarantee it is followed); the library in every base image, so in every ticket worker's sandbox; an allow-list for ticket workers, who may need a tool no one foresaw.
- **Why:** in a week of 457 sessions, 58% of $295 was cache writes, 99.7% of them at the one-hour price, and no reader paused long enough to need the hour; 51 of 154 failed tool calls were `import jsonschema`; and none of it could be seen without reading the trajectories by hand.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-19-airlock-session-costs-design.md)

## 29. A dropped connection is waited out, never taken for a disagreement or a failure

- **Chosen:** a fault of its own, `connection_lost`, read from Claude Code's output fields; the engine waits up to 15 minutes for the model's host to answer a plain connection, then runs the dropped stage again from its start, twice a run on its own count; if that does not work, the run stops, and never fails, hands back or starts a paid stage. A ticket worker that drops gets a fresh worker. A reader that wrote no answer is `reader_failed` and never compared.
- **Turned down:** letting a dropped ticket worker carry on in its sandbox, which keeps its unsaved work but needs a new line to the worker; counting the reruns against the two fresh-worker restarts; reading Claude Code's error wording.
- **Why:** on 19 December a reader lost its connection part way through a chunk. It ended `done` with every answer missing, every case "disagreed", and an explainer was paid to explain a dropped connection.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-19-airlock-connection-drops-design.md)

## 30. `airlock run` follows its lane, and waits with no model

- **Chosen:** with no ticket named, `airlock run` goes on after its run: it waits for the pull request to be merged or closed, for the meter's day to turn or for a usage limit to pass, then starts or resumes the next, and ends at anything that needs a person. `--once` is one run. `airlock stop` ends it from another terminal; the dashboard shows it and stays read-only.
- **Turned down:** a separate command, or a flag to turn following on (the owner, 21 December: it should be the default); a stop button on the dashboard, which would be its first route that changes anything; merging by airlock.
- **Why:** a model session did the waiting between runs. That spent tokens on waiting, and on 19 December the session was stopped three times and the factory stalled until someone noticed. airlock already knew everything the waiting needs.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-21-airlock-follow-design.md)

## 31. The ledger is a hash chain, and a broken one stops runs

- **Chosen:** every run and event adds a link that hashes the row and the link before it; `check`, `report`, `status`, `export` and the dashboard check the chain; a broken one starts nothing until the ledger is moved aside; each notification carries a link's hash, so copies are kept outside the ledger.
- **Turned down:** signing the links (the owner, 21 December: hashes and copies are enough); mending a broken chain; keeping a copy in the pull request, which would show the tool.
- **Why:** the ledger is the evidence of what the hidden tests decided, and it steers later runs: what earlier tickets delivered and what was spent are read from it. Nothing showed that a row had been changed.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-21-airlock-tamper-evident-ledger-design.md)

## 32. The owner's lessons reach every ticket worker, and a model may only suggest them

- **Chosen:** a file of the owner's, beside the lane file, of at most 4 KB, is given to every ticket worker of a lane that sets `lessons`, and to no reader, checker, explainer or saboteur. It is refused when it names a criterion or a scenario or quotes a hidden test. After a run, airlock counts with no model what has happened on two or more tickets, and a model drafts at most five lessons from it for the owner to adopt.
- **Turned down:** lessons in the specification, which would make every agreed answer stale; lessons that a worker or a model writes for the next worker, since nobody would have read them; giving them to readers, whose job is to read only the specification; only counting, with no draft (the owner, 21 December).
- **Why:** every worker starts knowing nothing of the last, so the same CI step or refused commit can cost an attempt on ticket after ticket. The owner saw it and had nowhere to say it but in each ticket.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-21-airlock-lessons-design.md)

## 33. Hidden tests run side by side, and only a pass counts there

- **Chosen:** up to four scenarios run at once, one for each processor of the test sandbox. One that does not pass is run again with nothing beside it, and that result counts. Beside others, a sealed program may use no TCP port. `at_once: 1` in the hidden tests' manifest runs them one by one.
- **Turned down:** letting a failure beside others stand, since a busy machine could then fail good work; longer time limits, which would change what a test asks; a sandbox for each scenario, since a Mac holds about two.
- **Why:** 59 of the 141 minutes of a real build went on hidden tests run one at a time, with no model at work.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-24-airlock-hidden-tests-side-by-side-design.md)

## 34. An answer format that has only grown carries the agreed answers

- **Chosen:** when the format has changed and every agreed answer of a chunk still fits it, checked on the host with no model, the chunk is checked and carried like any stale chunk, and its checker is shown what changed in the format. One that does not fit is read whole. The change to the specification may be 128 KB, and `check` says how large it is.
- **Added on 28 December:** the checker is handed the change in small parts, and the host checks that it was shown every line. What changed in the format is a list of places, not a diff, which was up to five times as long. On a trial with planted changes a checker left out a case because it never saw the line that changed it.
- **Turned down:** a pool over several lanes, which saves the same but mixes lanes' settings and limits; no sample, or a smaller one, since the sample has caught a case the checker missed; one checker for several chunks (the owner, 23 December).
- **Left out on 28 December:** a default value the host puts into older answers that lack a new member. No reader would have agreed it, and it could hide an answer that should be another. It can come back with a design note, if a project needs a new member in every answer.
- **Why:** any change to the format had every case read again, so a product that grew was given a lane for each new member, and each lane paid for readers of its own. One version cost $45 to check again when 19 cases were listed.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-27-airlock-one-pool-for-every-format-design.md)

## 35. Code quality is reported by a reader, and only a file's length sends work back

- **Chosen:** on a lane with `quality`, three parts, each optional. A file of guidelines in the repository, which every worker is told to follow and may not change. A limit on a source file's lines, which sends a passed attempt round once and never fails a ticket. A model that reads each change before it is delivered, and the whole project after every fifth ticket, and only reports.
- **Turned down:** a score for quality, which would be argued with or worked towards; a check for copied blocks, which fired on none of 26 past tickets of the third worked example, where the length limit would have fired on 15; airlock running lint, types and unused-code tools itself, since it names no language and the project's own check script is already part of the gate; letting the reviewer send work back, until its findings have been judged on ten or so tickets.
- **Why:** code can meet every hidden test and still be a mess the next person cannot change. In the third worked example one file grew to 1,879 lines a little at a time, and no single change looked wrong.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-26-airlock-code-quality-design.md)

## 36. A reviewer's findings go back to the worker, by their risk

- **Chosen:** the reviewer reads a passed attempt inside the build loop, rates each finding's risk and marks a fault. High and medium ones go back to the worker, in the reviewer's own words as the host cleaned them, until a review finds nothing new or the worker disputes what is left. Low ones are reported. With no attempt or money left and a high or medium one still open, or a high one that the worker disputes, nothing is delivered: the ticket is handed back as a draft with the findings at the top. The reading of the whole project comes before delivery, and a fault it finds in the ticket's own lines goes back too. This replaces "only reports" in decision 35.
- **Turned down:** delivering the last attempt that passed with the open findings at the top, as the design note first had it, since that lets a known issue through (the owner, 30 December); sending every finding back, which would send nearly every ticket round; one round only (the owner, 30 December); a second model to confirm a fault first, until wrong rounds turn out to be common.
- **Why:** on three real tickets of the third worked example the reviewer found a real fault that no hidden test saw. It reached the main branch, because its findings were only in a report. A fault found once should be put right in the ticket, and one found twice become a lesson or a guideline.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-30-airlock-review-sends-faults-back-design.md)

## 37. A model that declines is named, and nothing goes out unreviewed for it

- **Chosen:** airlock reads from the fields of Claude Code's output that a model declined to go on, and says so in the same fixed words for every role, with the model's name. A ticket worker's stops the run. A reviewer's fails it, and the attempt is handed back as a draft: nothing is delivered unreviewed. A reader's hands its chunk back, uncompared and unexplained. A saboteur's, a checker's, an explainer's or a drafter's is recorded as the reason there is nothing to show. A session its safeguards stopped, that then used no tool and has nothing to show, counts too: in the one real refusal on record the fallback model said no in an ordinary message, and no stop reason said so.
- **Turned down:** trying another model by itself, since which model does a job is the lane's to say and two readers must stay two models; reading what the model wrote, which changes and is text from outside; letting a ticket through when its review was declined (the owner, 30 December).
- **Why:** a saboteur whose model declined was recorded as having made no commit, which reads as an idle worker. In other roles the same thing looked like a dropped connection or a reader that disagreed about every case.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-30-airlock-say-when-a-model-refused-design.md)

## 38. A fault goes back when the ticket caused it, wherever it shows

- **Chosen:** the reviewer of a change also looks at the code that uses what changed. A fault that the reading of the whole project finds in code the ticket did not touch goes back too, when the reviewer names the line that brought it in and git shows that the ticket changed that line. That reader is given the ticket, so it can tell work left for later from work forgotten. The pull request lists what was found and put right.
- **Turned down:** sending back every fault of that reading, which would hold a ticket for what an earlier one did; the host working out by itself who uses what changed, which needs a tool for each programming language; leaving it all to the change's own reviewer, which missed the fault once where the other reading found it twice.
- **Why:** in the first real trial of decision 36, on a ticket known to have a fault, the change's reviewer missed it. The other reading found it, in a file the ticket had not touched, so nothing would have gone back. That reading also called the next ticket's work a fault, which would have.
- **What it does not promise:** a model's review is a net with holes. In the second trial the change's reviewer found that fault in two of five readings once it was told to look at the callers first, and the reading of the whole project missed it. A rule that matters needs a hidden test.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-30-airlock-review-finds-what-a-change-broke-design.md)

## 39. A limit catches a real problem, and never costs the work

- **Chosen:** a ticket ends when three attempts in a row bring it no further, judged by the host from what is already in the ledger. Cost and speed tell the owner and stop nothing: with `auto_raise` a ticket goes on past its expected cost, and a burn rate over the last two hours is a message. One high ceiling stays, `hard_usd`. Whatever limit stops a worker, its work is taken out, tested and handed back as a draft, and `airlock resume --usd` carries it on.
- **Turned down:** pausing or stopping work for its speed, since the slowest of six real tickets was the one that went in circles and the fastest did good work; a model that judges progress, which costs money at each attempt and can be wrong; tying the burn rate to the subscription's five-hour window (the owner, 31 December); no ceiling at all.
- **Why:** a ticket of the third worked example was stopped at its cost limit, one check from the end, and its sandbox was deleted with all it had made. It was finished by hand, which defeats the point.
- **Tried first:** the rule was run over the recorded tickets, 24 rounds of two attempts or more. It would have ended six of them, and none of the six got any further in that round.
- **What it costs:** a program hidden from the stop may call the model for up to two minutes more, uncounted on a `cap: engine` lane.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2026-12-31-airlock-keep-work-over-budget-design.md)

## 40. A model in a sandbox of its own writes the test inputs

- **Chosen:** with `writer` set, an agreement lane has a model write inputs for each criterion that has too few, before any reader starts. It is given the specification, the shape of a case, the inputs that are there and the criteria's ids. It writes no expected result. The host takes its files as data, gives them names of its own, and tells the owner how many cases each criterion has. Inputs written by hand work beside them.
- **Turned down:** having whoever writes the tickets write the inputs too, since someone who knows a hidden test can let it slip into a ticket; an agent on the owner's machine, which could read the answers and the code; a command of its own, which is one more thing to remember; letting the writer give an expected result, which would be a third reading that nobody compares.
- **Why:** the readers work out the answers, but until now nothing in airlock made the questions. A person, or a separate Claude session that airlock knew nothing of, did it, and nobody counted what each criterion had.
- **What it does not promise:** the writer reads the same specification as everyone else, so a rule that is missing there can be missing from the cases. Which criteria a case tries is the writer's own word. A criterion that has enough cases is not written for again when its rule changes.
- **First tried** with a real model on 2 January 2027, on a small made-up program with six criteria: three sessions wrote 82 inputs for $0.29, none was dropped, and two readers agreed on all 82 answers. It showed two faults, both mended since: a lane that raised `each` on the same specification got no more cases, and a later writer's word on an older case took the place of the earlier one's, so that a criterion's count could fall.

## Every decision, by date

The full dated list, small decisions included, is the table [Decisions made](https://github.com/floyda/airlock-lab/blob/main/docs/ROADMAP.md#decisions-made) in the notebook's roadmap.

## 40. A map of marks picks the older tests to check

- **Chosen:** after an edit to the rules, whoever made it marks the functions of the product that each edit touches. The product, as it was before the edit, plays the older tests in sandboxes, and only those that ran a marked function, or that it cannot speak for, go to the checkers, in packs of at most 120. A sample of the tests left out is read again, and one difference there ends the use of those marks. The map turns itself on when it can be used. Whatever is missing or fails, every older test is checked, as before.
- **Turned down:** a setting to turn it on by hand (the owner, 2 January); a model that says which older tests an edit touches with no trace, which is what the checkers are; marks in the specification, which readers are handed; a mark with a condition, which a wrong guess turns into a missed test; conditions or counters written into the product.
- **Why:** checking older tests is most of what an edit to a grown specification costs. On the third worked example's two real edits the map missed none of the changed answers, and eight made-up edits, tried with no model, missed none either and left out more than half of the tests.
- **What it does not promise:** a mark that is missing hides a test, and the sample is a net with holes. A product whose tests change one another, or whose functions airlock cannot see, has no map.
- [The design note](https://github.com/floyda/airlock-lab/blob/main/docs/specs/2027-01-01-airlock-map-of-marks-design.md)
