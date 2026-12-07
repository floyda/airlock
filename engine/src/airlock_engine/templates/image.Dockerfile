ARG AIRLOCK_BASE
FROM ${AIRLOCK_BASE}
# Add RUN lines that install what the project needs. Put programs in /usr/local/bin: ENV lines do not reach a
# sandbox. There is no build context, so nothing can be copied in from the repository. Leave /opt/airlock alone.
