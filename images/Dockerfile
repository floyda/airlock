FROM nvcr.io/nvidia/base/ubuntu:24.04
USER root

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git tar xz-utils util-linux \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.12.13 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy
RUN uv python install 3.14 \
 && ln -s "$(uv python find 3.14)" /usr/local/bin/python3

RUN curl -fsSL https://nodejs.org/dist/v22.11.0/node-v22.11.0-linux-arm64.tar.xz \
  | tar -xJ --strip-components=1 -C /usr/local \
 && npm install -g @anthropic-ai/claude-code@2.1.314 \
 && claude --version

COPY harness /opt/airlock/src/harness
RUN uv venv /opt/airlock/venv --python 3.14 \
 && uv pip install --python /opt/airlock/venv/bin/python /opt/airlock/src/harness \
 && ln -s /opt/airlock/venv/bin/airlock-harness /usr/local/bin/airlock-harness \
 && airlock-harness --version

RUN mkdir -p /sandbox && chown 1000:1000 /sandbox && chmod -R a+rX /opt
