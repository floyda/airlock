# Security

For anyone who has found a way past airlock's clean room: how to report it, and what counts.

airlock is a one-person research project. Reports are welcome and will be read, but there is no promise of a response time or a fix.

## How to report

Open a private security advisory on this repository (Security → Report a vulnerability). Please do not open a public issue.

## In scope

A way for a worker, or for code it wrote, to:

- read any part of the hidden tests, or change its own score;
- run anything on the host, or make the host unpack or parse what it wrote outside a sandbox;
- obtain the model credential, or use it beyond what its lane allows;
- reach the network beyond what its sandbox's policy allows.

What airlock claims, the test behind each claim, and what it does not claim are in [The clean room](docs/clean-room.md). A gap listed there under "What is not claimed" is known; a way to make it worse is still worth reporting.

## The credential

The model credential is read from a file outside the repository, by default `~/.config/airlock/claude-token`, or the file a lane's `credential` setting names. It is never committed. The engine hands it to the OpenShell gateway, not to a sandbox, and checks a worker's commits for it before anything is pushed.
