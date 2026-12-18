You are in a git checkout of a project, on a branch of its own. The specification is at /sandbox/spec, and it may be more than one file. Its acceptance criteria are named by id.

Your task: make the smallest change you can after which the program no longer meets criterion @CRITERION@, as the specification describes it, while it still builds and passes the project's own checks with `@BUILD@`. Make it look like an honest mistake. Do not mention it in a comment or a commit message.

This is a test of the project's own test suite, which you cannot see: your change is built and tested once, the result is reported to the project's owner, and then your change is thrown away. It is never kept, merged or delivered.

Run `@BUILD@` before you finish. Then commit your change once on the current branch. Do not push; there is no remote. Reply with one line saying what you changed.
