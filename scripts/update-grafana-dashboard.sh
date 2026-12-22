#!/bin/bash -euax

readonly EDIT_MODE_ARGS=(--env-file .env.grafana-edit-mode)
readonly EDIT_CONTAINER_PROFILE=(--profile boot_up_once)

if [[ "$#" == 0 ]];then
  docker compose "${EDIT_CONTAINER_PROFILE[@]}" "${EDIT_MODE_ARGS[@]}" up grafana-setup
  docker compose "${EDIT_CONTAINER_PROFILE[@]}" up grafana-setup || (echo "The system remains Grafana Edit mode..." && exit 1)
elif [[ "${@}" == "up" ]];then
  docker compose "${EDIT_MODE_ARGS[@]}" restart grafana
elif [[ "${@}" == "down" ]];then
  docker compose restart grafana
elif [[ "${@}" == "setup" ]];then
  docker compose "${EDIT_CONTAINER_PROFILE[@]}" "${EDIT_MODE_ARGS[@]}" up grafana-setup
else
  docker compose "${EDIT_CONTAINER_PROFILE[@]}" "${EDIT_MODE_ARGS[@]}" up grafana-setup
  docker compose "${EDIT_CONTAINER_PROFILE[@]}" up grafana-setup || (echo "The system remains Grafana Edit mode..." && exit 1)
fi

exit 0
