# OpenShell notes

What airlock relies on, checked by hand on OpenShell 0.1.11 with the MicroVM driver (4 December 2026).

## Custom image

Sandboxes start from the local Docker image by name:

    docker build -f images/Dockerfile -t airlock-base:dev .
    openshell sandbox create --name airlock-check --from airlock-base:dev \
      --policy images/policies/validator.yaml --detach --no-tty -- sleep infinity

The MicroVM driver exports the image's root filesystem itself ("Exporting local image rootfs"). The first start from a new image took about 30 seconds; later starts took about 2 seconds.

Starting from an exported archive (`--from /path/airlock-base.tar`) does not work with the gateway as installed. It fails with "caller driver config is disabled; a gateway administrator must enable allow_driver_config". We do not use archives.

After rebuilding the image under the same name, check that a new sandbox has the new content before trusting it: the driver keeps a cached root disk.

## User and writable folders

`id` prints `uid=1000(ubuntu) gid=1000(ubuntu)`. The working folder and `$HOME` are both `/sandbox`.

Under `images/policies/validator.yaml`:

- `touch /opt/airlock/x` and `touch /usr/x` fail with "Permission denied".
- `/sandbox` and `/tmp` are writable.
- Connecting to `1.1.1.1:443` fails with "Permission denied".
- Reading `/proc/1/environ` fails with "Permission denied".

The policy has to name three paths beyond the obvious folders. Without `/dev/null` (read-write), git stops with "could not open '/dev/null' for reading and writing" and Python cannot open it. Without `/proc` (read-only), Python cannot read `/proc/self/status`. `/dev/urandom` is listed read-only for the same reason.

## Exit statuses

`openshell sandbox exec -n NAME --no-tty -- sh -c 'exit 7'` exits with status 7 on the host. The launcher relies on this.

## Upload and download placement

- `openshell sandbox upload --no-git-ignore NAME local.tar /sandbox/.stage/in.tar`, where `in.tar` does not exist, creates exactly that file. The same holds for a path under `/tmp`.
- `openshell sandbox download NAME /sandbox/.stage/in.tar /host/dl.tar` creates exactly `/host/dl.tar`, byte for byte the same.
- Download refuses any path outside `/sandbox`: "sandbox source path '/tmp/stage/in' is outside the sandbox workspace (/sandbox)". Anything to be copied out must first be put under `/sandbox`.

## Versions in the image

| Tool | Version |
|---|---|
| Base | `nvcr.io/nvidia/base/ubuntu:24.04` |
| Python | 3.14.7 (installed by uv 0.12.13) |
| Node | 22.11.0 |
| Claude Code | 2.1.314 |
| git | 2.43.0 |
| airlock-harness | 0.1.0 |

## Claude Code in a worker sandbox

Claude Code 2.1.314 runs headless in a worker sandbox with the subscription token.

- The only host it needs is `api.anthropic.com:443`, with `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` set. No other host was added.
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

## Hiding the token with a provider

It works. With a provider, the sandbox never holds the real token: the environment variable holds a placeholder (`openshell:resolve:env:v…_CLAUDE_CODE_OAUTH_TOKEN`) and the proxy swaps in the real value on requests to the model API.

No provider profiles ship with OpenShell 0.1.11, so one has to be imported:

```yaml
id: model-token
display_name: Model API token
description: Subscription token for the model API, added by the proxy.
category: other
credentials:
  - name: CLAUDE_CODE_OAUTH_TOKEN
    description: OAuth token
    env_vars: [CLAUDE_CODE_OAUTH_TOKEN]
    required: true
    auth_style: bearer
    header_name: Authorization
endpoints:
  - host: api.anthropic.com
    port: 443
    protocol: rest
    access: full
binaries:
  - /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe
```

```bash
openshell profile lint -f model-token.yaml
openshell profile import -f model-token.yaml
CLAUDE_CODE_OAUTH_TOKEN="$(cat ~/.config/airlock/claude-token)" \
  openshell provider create --name model-token --type model-token --credential CLAUDE_CODE_OAUTH_TOKEN
openshell sandbox create --name NAME --from airlock-base:dev --policy images/policies/validator.yaml \
  --provider model-token --env CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 --detach --no-tty -- sleep infinity
```

What was seen:

- Claude Code replied normally; the real token was not in the environment of any process in the sandbox, nor in any file under `/tmp`, `/sandbox`, `/etc` or `/run`.
- The provider brings its own network rule. A policy that also lists `api.anthropic.com:443` is refused as a conflict, so the policy file must have no network section (the validator policy was used).
- `curl` to the model API from the same sandbox was refused, and so was `example.com`: only the named program gets through.
- The provider keeps the token in the gateway's store until it is deleted. The provider and profile made for this check were deleted afterwards.
- Not checked: the profile's endpoint shows "Enforcement: audit (default)"; what that means for requests outside `access: full` was not explored.

Piece 2 still uses `--env-from`. Moving the launcher to a provider is a piece 3 decision; it would remove the need for most of the token scanning.
