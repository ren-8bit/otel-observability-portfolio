ARG AIOPS_GO_VERSION=1.23
ARG AIOPS_NODE_VERSION=22
ARG UV_IMAGE=astral/uv:python3.13-trixie-slim

FROM golang:${AIOPS_GO_VERSION}-bookworm AS go-toolchain
FROM ${UV_IMAGE} AS uv-bin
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
COPY --from=uv-bin /usr/local/bin/uv /usr/local/bin/
COPY --from=uv-bin /usr/local/bin/uvx /usr/local/bin/

ENV GOPATH=${WORKING_DIR}/go
ENV GOCACHE=${WORKING_DIR}/go-cache
ENV GOTOOLCHAIN=auto
ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_PYTHON_INSTALL_DIR=/opt/python
ENV UV_PYTHON_PREFERENCE=only-managed
ENV UV_PROJECT_ENVIRONMENT=/opt/aiops-venv
ENV PREFECT_HOME=/tmp/${AIOPS_RUN_USER_NAME}/.prefect
ENV PREFECT_ANALYTICS_ENABLED=false
ENV PATH="/opt/aiops-venv/bin:/usr/local/go/bin:${GOPATH}/bin:${PATH}"

RUN npm install -g @anthropic-ai/claude-code \
  && npm cache clean --force

RUN uv python install 3.12
RUN chown -R ${AIOPS_RUN_USER_NAME}: /opt

RUN mkdir -p /home/claude/.prefect && chown -R claude:claude /home/claude/.prefect

USER ${AIOPS_RUN_USER_NAME}
ENV HOME=/tmp/${AIOPS_RUN_USER_NAME}

WORKDIR /workspace/aiops/operator 
COPY pyproject.toml uv.loc[k] ./
RUN uv sync --no-install-project

COPY src ./src
RUN uv sync

USER root

COPY scripts/entrypoint.sh /usr/local/bin/aiops-entrypoint.sh
RUN chmod 755 /usr/local/bin/aiops-entrypoint.sh

USER ${AIOPS_RUN_USER_NAME}

WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/aiops-entrypoint.sh"]
CMD ["sleep", "infinity"]
