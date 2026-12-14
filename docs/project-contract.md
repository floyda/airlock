# What a project provides

Written from `airlock_engine/contract.py`; do not edit by hand. `airlock init` puts a copy in a new project. Each section is a rule the project must keep for a lane to run; the worker is told the same rules, filled in from the lane, at the start of every stage.

## The build command

`build.command` is run in the repository's top folder, in a fresh sandbox that holds one commit and nothing else, for at most `budgets.stage_minutes`. It must leave the finished program in `build.built_dir`, no larger than `build.max_mb` megabytes. A build that fails, or leaves no such folder, is the work's own failure, and the worker is shown the end of its output.

## Checking the work where it is written

The worker's sandbox starts from the dev image, as the build sandbox does. So a worker may run the build command, and every tool the dev image holds, as often as it likes while it works. A tool the worker uses to check its own work, such as one that shows it what it built, belongs in the dev image, never in the run image: the hidden tests' sandbox is not changed for it. The build that is judged is still made afresh, from the commit alone, in a sandbox of its own.

## The built folder stands alone

Only `build.built_dir` is carried to the test sandbox. That sandbox starts from the run image, has no network, and holds none of the build's tools. Everything the program needs when it runs, its dependencies included, must be in the built folder or in the run image.

## Entry points

The hidden tests start the program by the paths their manifest names, relative to the built folder. The worker is told those names and paths, and, after each attempt, which acceptance criteria are met and, for each that is not, how many of the hidden checks under it fail out of how many: nothing else about the tests.

## Package hosts

`packages` lists the hosts the worker sandbox and the build sandbox may download from. They are open on port 443 for downloads only, to every program in those two sandboxes. Beyond them, the worker reaches only the model it runs on, through the credential's provider; the build reaches nothing else, and the test sandbox has no network whatever the lane says. A lane that lists none gives the build no network, and the worker its model alone.

## The lock file

A project that downloads dependencies commits a lock file that names each at an exact version, so that the build fetches what the worker tested with. `lock` gives its path; a pull request then says whether it changed.

## The environment in a sandbox

`ENV` lines in an image definition do not reach commands run in a sandbox. Programs are found on the default path (`/usr/local/sbin`, `/usr/local/bin`, `/usr/sbin`, `/usr/bin`, `/sbin`, `/bin`), so an image puts its tools there, and anything else is set inside the build command or its script. A worker and a build may read `/usr`, `/lib`, `/etc`, `/bin` and `/sbin`, and write the repository and `/tmp`. The base image also holds what airlock itself needs to run; a project must not rely on it, and names what it needs in its own definitions.

## The two images

`images.dev` is the definition of the image the worker and the build run in; `images.run` is the image the finished program is tested in. Each begins `ARG AIRLOCK_BASE` and `FROM ${AIRLOCK_BASE}` and has no other `FROM`. Each is built with no build context, so it cannot copy files from the repository. The host builds both from the base branch, with `airlock images`, and never from a ticket's branch: a worker may propose a change to either in its pull request, and it takes effect once a person has merged it and built the images again. An image that changes the harness under `/opt/airlock` is refused. `ARG AIRLOCK_BASE` has no default, since airlock always names the base when it builds, so Docker's `InvalidDefaultArgInFrom` warning is expected. The base image holds a language runtime and its package manager in `/usr/local`, for airlock's own tools. An image that installs another version of either there removes the base's first, since two versions of a package manager in one folder can break it, and installs any system library the new version needs.
