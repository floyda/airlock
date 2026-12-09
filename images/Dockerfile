# The base image and uv are named by digest; Python, Node and Claude Code are named by exact version.
# Not pinned: the Node download has no checksum, Claude Code's npm dependencies float, and git and the other
# apt packages are whatever the pinned base's archives serve on the day of the build.
# The label below and the image id a run records say which image was used; they do not make a rebuild identical.
# To move the base or uv, replace its digest (docs/openshell-notes.md says how). Each can be given in place of its
# default with `airlock-sandbox build-image --build-arg BASE=...` or `--build-arg UV_IMAGE=...`, for example to pull
# through a mirror; the defaults are what a build with no arguments uses.
ARG BASE=nvcr.io/nvidia/base/ubuntu:24.04@sha256:8b39ffabffe34dbd03644f0d92e82587681bca5ced1cf762a9c9d6523e177b17
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.12.13@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6

FROM ${UV_IMAGE} AS uv

FROM ${BASE}
USER root
ARG TARGETARCH

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git tar xz-utils util-linux procps \
 && rm -rf /var/lib/apt/lists/*

# Extra certificate authorities, for a network that replaces public certificates with its own: any *.crt or *.pem
# file in images/extra-ca/ (git ignores all but .gitkeep there). It must come after ca-certificates is installed.
# uv, Python and curl are pointed at the system store, and Node (so npm) is given it as extra trust, for the
# build's own steps only: these are build arguments, not ENV, so the image's environment is what it was before and
# nothing here can meet whatever a sandbox's supervisor sets for the commands it runs. The COPY below puts the folder
# in a layer of its own before the script reads it: the script refuses a file holding a private key, and a refused
# build leaves no image, but a key never belongs in that folder. The script and the folder are removed as they are
# used, so with an empty folder the finished image's files are what they were; the two COPY layers still hold them.
COPY images/extra-ca/ /tmp/extra-ca/
COPY images/extra-ca.sh /usr/local/sbin/airlock-extra-ca
RUN /usr/local/sbin/airlock-extra-ca /tmp/extra-ca && rm /usr/local/sbin/airlock-extra-ca
ARG SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
ARG NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy
RUN uv python install 3.14.7 \
 && ln -s "$(uv python find 3.14.7)" /usr/local/bin/python3

# Node for the architecture being built, not arm64 only.
RUN case "$TARGETARCH" in \
      arm64) node_arch=arm64 ;; \
      amd64) node_arch=x64 ;; \
      *) echo "no Node build for architecture '$TARGETARCH'" >&2; exit 1 ;; \
    esac \
 && curl -fsSL "https://nodejs.org/dist/v22.11.0/node-v22.11.0-linux-$node_arch.tar.xz" \
  | tar -xJ --strip-components=1 -C /usr/local \
 && npm install -g @anthropic-ai/claude-code@2.1.314 \
 && claude --version

COPY harness /opt/airlock/src/harness
RUN uv venv /opt/airlock/venv --python 3.14.7 \
 && uv pip install --python /opt/airlock/venv/bin/python /opt/airlock/src/harness \
 && ln -s /opt/airlock/venv/bin/airlock-harness /usr/local/bin/airlock-harness \
 && airlock-harness --version

RUN mkdir -p /sandbox && chown 1000:1000 /sandbox && chmod -R a+rX /opt

# Which harness source this image was built from: a hash of its .py files, given by the build command.
ARG HARNESS_HASH=unknown
LABEL airlock.harness_hash=$HARNESS_HASH
