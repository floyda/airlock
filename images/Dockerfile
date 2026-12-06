# Every input is named exactly, so the same checkout builds the same image.
# The base and uv are named by digest; to move either, replace its digest (docs/openshell-notes.md says how).
FROM nvcr.io/nvidia/base/ubuntu:24.04@sha256:8b39ffabffe34dbd03644f0d92e82587681bca5ced1cf762a9c9d6523e177b17
USER root
ARG TARGETARCH

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git tar xz-utils util-linux procps \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.12.13@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6 /uv /usr/local/bin/uv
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
