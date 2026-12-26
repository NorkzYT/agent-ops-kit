ARG BASE=scratch
FROM ${BASE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends git make ripgrep curl \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=755 agent-cli /usr/local/bin/hermes
