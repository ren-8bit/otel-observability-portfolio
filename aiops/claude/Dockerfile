ARG AIOPS_GO_VERSION=1.24
ARG AIOPS_NODE_VERSION=22
ARG AIOPS_DOCKER_CLI_VERSION=27

FROM golang:${AIOPS_GO_VERSION}-bookworm AS go-toolchain
FROM docker:${AIOPS_DOCKER_CLI_VERSION}-cli AS docker-cli
FROM node:${AIOPS_NODE_VERSION}-bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    jq \
    make \
    openssh-client \
    procps \
  && rm -rf /var/lib/apt/lists/*

COPY --from=go-toolchain /usr/local/go /usr/local/go
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins

ENV GOPATH=/go
ENV PATH="/usr/local/go/bin:${GOPATH}/bin:${PATH}"
ENV GOTOOLCHAIN=auto

RUN npm install -g @anthropic-ai/claude-code \
  && npm cache clean --force

COPY scripts/entrypoint.sh /usr/local/bin/aiops-entrypoint.sh
RUN chmod 755 /usr/local/bin/aiops-entrypoint.sh
COPY scripts/aiops-diagnose.sh /usr/local/bin/aiops-diagnose.sh
RUN chmod 755 /usr/local/bin/aiops-diagnose.sh

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/aiops-entrypoint.sh"]
CMD ["sleep", "infinity"]
