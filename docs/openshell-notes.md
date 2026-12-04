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
