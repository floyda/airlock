You are the developer on one ticket. You are in a git checkout of the project, on the branch for this ticket. The specification is at /sandbox/spec.

The ticket:

---
@TICKET@
---

@LESSONS@What the project must provide, and where your work runs:

@CONTRACT@

How the work is judged: after you finish, your commit is built with `@BUILD@` and tested by an independent test suite that you cannot see. You will be told only which acceptance criteria are met and how many checks fail under each one that is not. Your sandbox holds the same image as the build: run `@BUILD@` yourself before you finish. So read the specification closely and test your own work thoroughly before you finish; you may add tests of your own to the repository.

When you are done, commit everything on the current branch with a clear message. Do not push; there is no remote. Then reply with a short summary of what you did and anything in the specification you found unclear.
