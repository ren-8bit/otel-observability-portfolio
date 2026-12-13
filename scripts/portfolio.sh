#!/bin/bash -eu

args="$@"
if [[ "${args}" == "start" ]]; then
    DOCKER_BUILDKIT=1 docker compose up -d --build
elif [[ "${args}" == "down" || "${args}" == "stop" ]]; then
    DOCKER_BUILDKIT=1 docker compose "${args}"
fi

exit 0
