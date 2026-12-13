#!/bin/bash -eu

docker run --rm -v "$PWD/app/backend:/src" -w /src golang:1.23-alpine go mod tidy

docker network inspect ssl_proxy_net >/dev/null 2>&1 || docker network create ssl_proxy_net
grep -qxF 'docker-compose.override.yml' .gitignore 2>/dev/null || echo 'docker-compose.override.yml' >> .gitignore

cat << 'EOF' > docker-compose.override.yml
services:
  envoy:
    ports:
      - "127.0.0.1:8080:8080"
EOF

exit 0
