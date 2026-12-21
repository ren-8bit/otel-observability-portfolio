#!/bin/bash -euax

readonly EDIT_MODE_ARGS=(--env-file .env.grafana-edit-mode)
readonly EDIT_CONTAINER_PROFILE=(--profile boot_up_once)

docker compose "${EDIT_CONTAINER_PROFILE[@]}" "${EDIT_MODE_ARGS[@]}" up grafana-setup
docker compose "${EDIT_CONTAINER_PROFILE[@]}" up grafana-setup || (echo "The system remains Grafana Edit mode..." && exit 1)

exit 0
