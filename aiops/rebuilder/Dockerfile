ARG GO_VERSION=1.23
ARG DOCKER_CLI_VERSION=27

FROM golang:${GO_VERSION}-alpine AS builder
WORKDIR /src
COPY app/cmd/server/main.go .
RUN go mod init rebuilder \
  && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /usr/local/bin/rebuilder .

FROM docker:${DOCKER_CLI_VERSION}-cli
COPY --from=builder /usr/local/bin/rebuilder /usr/local/bin/rebuilder
EXPOSE 8090
ENTRYPOINT ["/usr/local/bin/rebuilder"]
