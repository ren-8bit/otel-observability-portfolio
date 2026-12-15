#!/bin/sh
set -eu

DEBUG_MODE="${DEBUG_MODE:-false}"

INTERVAL_SEC="${INTERVAL_SEC:-45}"
CURL_MAX_TIME="${CURL_MAX_TIME:-5}"
UA="portfolio-synthetic-probe/bot/1.0"

# Envoy 経由チェック先
ENVOY_BASE_URL="${ENVOY_BASE_URL:-http://envoy:8080}"
FRONTEND_URL="${ENVOY_BASE_URL}${FRONTEND_URL:-/__health/front}"
ENABLE_BACKEND_LOAD="${ENABLE_BACKEND_LOAD:-true}"
BACKEND_API_PATH="${ENVOY_BASE_URL}${BACKEND_API_PATH:-/__health/backend}"
BACKEND_API_METHOD="${BACKEND_API_METHOD:-GET}"
BACKEND_API_TOKEN="${BACKEND_API_TOKEN:-fe-spa}"

RUNNING=1
trap 'RUNNING=0; kill "$SLEEP_PID" 2>/dev/null || true' TERM INT

# For Debug
BACKEND_ARGS="-X ${BACKEND_API_METHOD} -H \"Content-Type: application/json\" -H \"X-Portfolio-Client: ${BACKEND_API_TOKEN}\" ${BACKEND_API_PATH}"
if (( "${DEBUG_MODE}" == "true" ));then
  echo "via_envoy_frontend args:" "${FRONTEND_URL}"
  echo "via_envoy_backend args:" "${BACKEND_ARGS}"
fi

probe() {
  name="$1"
  shift
  result=$(curl -sS -o /dev/null -w "%{http_code} %{time_total}" --max-time "${CURL_MAX_TIME}" -A "${UA}" "$@" || echo "ERR 0")
  code=$(printf '%s' "${result}" | awk '{print $1}')
  latency=$(printf '%s' "${result}" | awk '{print $2}')

  level="INFO"
  case "${code}" in
    2??|3??) level="INFO" ;;
    *) level="WARN" ;;
  esac

  printf '%s level=%s target=%s status=%s latency_s=%s\n' \
    "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "${level}" "${name}" "${code}" "${latency}"
}

echo "synthetic-probe started (interval=${INTERVAL_SEC}s)"

while [ "${RUNNING}" -eq 1 ]; do
  # probe "direct_envoy" "${ENVOY_DIRECT_URL}"

  # トレース用トラフィック生成
  probe "via_envoy_frontend" "${FRONTEND_URL}"

  if [ "${ENABLE_BACKEND_LOAD}" = "true" ]; then
    probe "via_envoy_backend" -X "${BACKEND_API_METHOD}" -H "Content-Type: application/json" \
            -H "X-Portfolio-Client: ${BACKEND_API_TOKEN}" "${BACKEND_API_PATH}"
  fi

  sleep "${INTERVAL_SEC}" 2>/dev/null || true
done

echo "synthetic-probe stopped"

exit 0
