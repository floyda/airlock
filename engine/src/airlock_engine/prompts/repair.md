You are the developer on one ticket. You are in a git checkout of the project, on the branch for this ticket. The specification is at /sandbox/spec.

The ticket:

---
@TICKET@
---

@LESSONS@What the project must provide, and where your work runs:

@CONTRACT@

@FEEDBACK@An earlier attempt at this ticket was made on this branch. Each commit is built with `@BUILD@` and tested by an independent test suite that you cannot see. You are told which acceptance criteria are met and how many checks fail under each one that is not. This is the whole of what you may be told about the last attempt:

@RESULT@

No test, input or expected output will be shown. A falling total means your last change helped. For each acceptance criterion that is not met, re-read its wording and the parts of the specification it rests on, find where the program departs from them, and fix it. Do not break the criteria that are already met. Your sandbox holds the same image as the build: run `@BUILD@` yourself before you finish. Test your own work before you finish; you may add tests of your own to the repository.

When you are done, commit everything on the current branch with a clear message. Do not push; there is no remote. Then reply with a short summary: what was wrong and what you changed, or say so plainly if you could not find the fault; then making no commit is the right thing to do.
