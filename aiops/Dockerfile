FROM debian:12.15-slim

RUN apt update && apt install -y ca-certificates curl gnupg
RUN curl -fsSL https://claude.ai/install.sh | bash

RUN ln -s /root/.local/bin/claude /bin/claude

# TODO: Use not root
