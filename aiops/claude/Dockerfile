ARG AIOPS_GO_VERSION=1.23
ARG AIOPS_NODE_VERSION=22

FROM golang:${AIOPS_GO_VERSION}-bookworm AS go-toolchain
FROM node:${AIOPS_NODE_VERSION}-bookworm-slim

ARG AIOPS_RUN_USER_NAME=claude
ARG WORKING_DIR=/tmp

RUN useradd -m -d /tmp/${AIOPS_RUN_USER_NAME} -s /bin/bash ${AIOPS_RUN_USER_NAME} && \
      chown -R ${AIOPS_RUN_USER_NAME}: /tmp/${AIOPS_RUN_USER_NAME}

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

ENV GOPATH=${WORKING_DIR}/go
ENV GOCACHE=${WORKING_DIR}/go-cache
ENV PATH="/usr/local/go/bin:${GOPATH}/bin:${PATH}"
ENV GOTOOLCHAIN=auto

RUN npm install -g @anthropic-ai/claude-code \
  && npm cache clean --force

COPY scripts/entrypoint.sh /usr/local/bin/aiops-entrypoint.sh
RUN chmod 755 /usr/local/bin/aiops-entrypoint.sh
COPY scripts/aiops-diagnose.sh /usr/local/bin/aiops-diagnose.sh
RUN chmod 755 /usr/local/bin/aiops-diagnose.sh

USER ${AIOPS_RUN_USER_NAME}
ENV HOME=/tmp/${AIOPS_RUN_USER_NAME}
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/aiops-entrypoint.sh"]
CMD ["sleep", "infinity"]
