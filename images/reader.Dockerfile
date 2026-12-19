# airlock's reader layer: the base image, and a JSON Schema library in its python3. Readers, checkers and
# explainers are handed answer.schema.json and asked that each answer fit it, so they try to check their answers.
# `airlock-sandbox build-image` builds this on top of every base image it builds. Ticket sandboxes never start
# from it. Each package is named by exact version and taken as a wheel only; nothing else changes.
ARG AIRLOCK_BASE
FROM ${AIRLOCK_BASE}
ARG SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
RUN uv pip install --python /usr/local/bin/python3 --break-system-packages --only-binary :all: \
      jsonschema==4.26.0 attrs==26.1.0 jsonschema-specifications==2025.9.1 referencing==0.37.0 rpds-py==2026.9.1 \
 && python3 -I -c "import jsonschema" \
 && chmod -R a+rX /opt/python
