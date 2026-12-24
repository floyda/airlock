# OpenShell notes

What airlock relies on, checked by hand on OpenShell 0.1.11 with the MicroVM driver (4 December 2026).

## Custom image

Sandboxes start from the local Docker image by name:

    docker build -f images/Dockerfile -t airlock-base:dev .
    openshell sandbox create --name airlock-check --from airlock-base:dev \
      --policy images/policies/validator.yaml --detach --no-tty -- tail -f /dev/null

The MicroVM driver exports the image's root filesystem itself ("Exporting local image rootfs"). The first start from a new image took about 30 seconds; later starts took about 2 seconds.

Starting from an exported archive (`--from /path/airlock-base.tar`) does not work with the gateway as installed. It fails with "caller driver config is disabled; a gateway administrator must enable allow_driver_config". airlock does not use archives.

After rebuilding the image under the same name, check that a new sandbox has the new content before trusting it: the driver keeps a cached root disk.

## User and writable folders

`id` prints `uid=1000(ubuntu) gid=1000(ubuntu)`. The working folder and `$HOME` are both `/sandbox`.

Under `images/policies/validator.yaml`:

- `touch /opt/airlock/x` and `touch /usr/x` fail with "Permission denied".
- `/sandbox` and `/tmp` are writable.
- Connecting to `1.1.1.1:443` fails with "Permission denied".
- Reading `/proc/1/environ` fails with "Permission denied".

The policy has to name three paths beyond the obvious folders. Without `/dev/null` (read-write), git stops with "could not open '/dev/null' for reading and writing" and Python cannot open it. Without `/proc` (read-only), Python cannot read `/proc/self/status`. `/dev/urandom` is listed read-only for the same reason.

Under `images/policies/worker.yaml` the read-only list names `/opt/python` and not `/opt`. In a worker sandbox `/opt/airlock` (the harness source and its virtualenv) can then be neither listed nor read, and `airlock-harness` does not run; `python3`, which lives under `/opt/python`, does. With `/opt` taken off the list altogether Python stops working.

## Processors

On the VM driver every sandbox has 2 processors and 2 GB of memory. `sandbox create --cpu 4` is accepted and changes nothing: the sandbox still has 2 (seen on OpenShell 0.1.11, 24 December 2026). The number is the gateway's, for every sandbox alike: `vcpus = 4` under `[openshell.drivers.vm]` in the gateway's config file, then `brew services restart openshell`, with no sandbox running. The harness runs one hidden test for each processor, four at most, so this is what makes it faster ([Side by side](interfaces.md#side-by-side)).

## Exit statuses

`openshell sandbox exec -n NAME --no-tty -- sh -c 'exit 7'` exits with status 7 on the host. The launcher relies on this.

## Upload and download placement

- `openshell sandbox upload --no-git-ignore NAME local.tar /sandbox/.stage/in.tar`, where `in.tar` does not exist, creates exactly that file. The same holds for a path under `/tmp`.
- `openshell sandbox download NAME /sandbox/.stage/in.tar /host/dl.tar` creates exactly `/host/dl.tar`, byte for byte the same.
- Download refuses any path outside `/sandbox`: "sandbox source path '/tmp/stage/in' is outside the sandbox workspace (/sandbox)". Anything to be copied out must first be put under `/sandbox`.

## Versions in the image

| Tool | Version | Pinned by |
|---|---|---|
| Base | `nvcr.io/nvidia/base/ubuntu:24.04` | digest in the default of `ARG BASE` |
| uv | 0.12.13 | digest in the default of `ARG UV_IMAGE` |
| Python | 3.14.7 | `uv python install 3.14.7` |
| Node | 22.11.0 | the download URL, for the architecture being built (`arm64` or `x64`); the download is not checked against a checksum |
| Claude Code | 2.1.314 | `npm install -g @anthropic-ai/claude-code@2.1.314`; its own npm dependencies are not pinned |
| git | whatever apt serves (2.43.0 when checked) | not pinned: installed with `apt-get` |
| airlock-harness | the checkout's | label `airlock.harness_hash` |

To move the base or uv: `docker buildx imagetools inspect <image>:<tag> --format '{{json .Manifest.Digest}}'`, put the digest in the Dockerfile, rebuild, and run the sandbox tests. Packages installed with `apt-get` (git among them) are whatever the pinned base's package lists give on the day of the build; they are not pinned one by one. Two builds of the same checkout are therefore not guaranteed identical.

The image carries the label `airlock.harness_hash`: a hash of the harness source it was built from. `airlock check` notes when it differs from the checkout's, and every run records the image's id and label in its `prepare` output. They are for telling which image a run used, not for rebuilding it exactly.

## Claude Code in a worker sandbox

Claude Code 2.1.314 runs headless in a worker sandbox with the subscription token.

- The only host it needs is `api.anthropic.com:443`. No other host was added. `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` is not needed: the launcher does not set it, and Claude Code runs without it.
- Claude Code is a native program, not a node script. The policy must name `/usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe`; a policy naming `/usr/local/bin/node` lets nothing through.
- Command: `claude -p "<prompt>" --output-format json --dangerously-skip-permissions --max-turns N </dev/null`, with `HOME=/tmp/home` and the working folder `/sandbox`. Without `</dev/null` it waits on stdin.
- The JSON result has `total_cost_usd` (about $0.02 for a one-word reply on a first run), `num_turns`, `usage` and `modelUsage`.
- A bad token gives a clean `401 Invalid bearer token` in the result, so a 401 proves the network path.

Other things found while building the launcher:

- Sandbox names are at most 19 characters.
- `sandbox exec` sources login files unless `--no-login-shell` is given. The launcher always gives it.
- A sandbox has only `lo` and `dummy0`: no IPv4 address and no route. All traffic goes through the OpenShell proxy.
- Sandbox DNS answers every name with a made-up `198.18.0.x` address, so a successful lookup proves nothing about reachability.
- The first start from a new image takes about 30 seconds; later starts about 2 seconds.

## The token stays outside the sandbox

The launcher gives a worker sandbox an OpenShell **provider** in place of the token. The sandbox's `CLAUDE_CODE_OAUTH_TOKEN` holds a placeholder (`openshell:resolve:env:v…`), and the proxy swaps in the real token on requests to the model API.

How it is set up, on every `airlock-sandbox worker` run that has a token file:

- The profile is `images/providers/airlock-model.json`. No profiles ship with OpenShell 0.1.11. The launcher imports it if the gateway does not have it, and updates the gateway's copy when it says something different from the file. An update must carry the `resource_version` the gateway holds now, which is why the launcher exports the profile first; the file is JSON so the two can be compared without a YAML library.
- The provider `airlock-model` is created, or given the token file's current value. The value travels in the environment of the `openshell` command, never on its command line.
- The sandbox is started with `--provider airlock-model`. With no token file there is no provider, and the sandbox has no way out at all.

What was checked:

- The real token is not in the environment of any process in the sandbox (`images/tests/test_sandbox_escape.py`).
- The provider brings the network rule for `api.anthropic.com:443`. A policy file that lists the same host is refused as a conflict, so `worker.yaml` has no network section.
- Only Claude Code gets through: `curl` and `node` are refused the model API, and every other host is refused to everything.
- The endpoint's enforcement is `enforce`, and it carries a list of allowed method and path pairs in place of `access: full`: `POST /v1/messages` and the handful of `/api/` and `/mcp-registry/` paths Claude Code 2.1.314 calls when it starts. The Files and Batches APIs are not on it. Claude Code is started with web fetch disallowed, always: it fetches from inside the sandbox, which can reach only this host. Web search is disallowed only on a lane with `web_search: false`; it runs at the provider, inside `POST /v1/messages`, and needs no path of its own. These flags stop an accident, a well-behaved Claude Code, and not a hostile worker that starts a Claude Code of its own; the provider's path list and, with the meter, its body check are what stand against that.
- A longer real run works through the proxy: 21 turns, 157 seconds, writing and running tests in the toy repo.
- On the host, the gateway keeps the token encrypted in `~/.local/state/openshell/gateway/openshell.db`, with the key in `credentials/key-encryption-key.bin` beside it. Both are mode 600. No plain, base64 or hex copy of the token was found there. This protects it about as well as the token file does: the same user can read both.

What it does not do: stop a worker spending the subscription. A worker can still run Claude Code for as long as its sandbox lives.

To remove the token from the gateway: `openshell provider delete airlock-model`.

The redaction of worker output and the scan of the returned repo are kept as a backstop.

## The sandbox's main process

Every sandbox is created with `tail -f /dev/null` as its main process. A process inside the sandbox can end that main process; nothing in the sandbox protects it. OpenShell then reports the sandbox with phase `Error`, `exit_code` 143 and a condition `Ready`, status `False`, reason `MainProcessFailed` ("Canonical main process exited with status 143"), and refuses every later `sandbox exec` with "is not ready (phase: Error)". `openshell sandbox get NAME -o json` shows this; the launcher reads it into the error before it deletes the sandbox, and the engine answers with a fresh worker.

What happens to a command already running when the main process dies (checked on 5 December 2026 by `engine/tests/test_sandbox_engine.py`, which ends the main process from inside a worker sandbox while the scripted worker sleeps): the running `sandbox exec` is not ended. The worker went on, committed, printed its closing line and exited 0 about 30 seconds later, and the stage finished as if nothing had happened. Only the next command into the sandbox failed: the collect stage's `sandbox exec` was refused at once with "is not ready (phase: Error)", which the engine reads as `worker_lost` and answers with a fresh worker. So the loss is found at the next exec, not by the one in flight, and nothing waits for the stage's time limit.

## A second provider, for an API key

`images/providers/airlock-model-key.json` holds a Console API key in the same way the first holds the subscription token. The key travels in the `x-api-key` header, so the profile's credential has `auth_style: header` and `header_name: x-api-key`; Claude Code reads the placeholder from `ANTHROPIC_API_KEY`. The profile passes `openshell profile lint`. A real run passed through it on 5 December 2026: the toy ticket on the `toy-key` lane, 6 turns, 6 of 6 criteria met, $0.07, a pull request opened. The report showed the cache written with a five-minute life; the same ticket on the subscription the same day wrote it with a one-hour life ($0.09).

## A process left running by `sandbox exec`

A process started in the background by one `sandbox exec` (`nohup sh -c … &`) goes on running after that exec returns, until the sandbox is deleted. The worker session relies on this for its supervisor (checked on 6 December 2026 by `images/tests/test_sandbox_session.py`). Deleting a sandbox ends a `sandbox exec` that is still running in it: the third sandbox test (`kill` under a running `sleep 300`) saw the command end and the sandbox gone within its 60-second bound, counted from five seconds before the kill.
