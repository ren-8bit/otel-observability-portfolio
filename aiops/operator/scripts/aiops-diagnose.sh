#!/usr/bin/env bash
set -euo pipefail

# 接続先
PROMETHEUS_URL="${PROMETHEUS_URL:-http://prometheus:9090}"
LOKI_URL="${LOKI_URL:-http://loki:3100}"
TEMPO_URL="${TEMPO_URL:-http://tempo:3200}"

ENVOY_BASE_URL="${ENVOY_BASE_URL:-http://envoy:8080}"
ENVOY_DIRECT_URL="${ENVOY_DIRECT_URL:-http://envoy:9901/ready}"
FRONTEND_DIRECT_URL="${FRONTEND_DIRECT_URL:-http://frontend:80/__health/front}"
BACKEND_DIRECT_URL="${BACKEND_DIRECT_URL:-http://backend:8080/__health/backend}"
GRAFANA_DIRECT_URL="${GRAFANA_DIRECT_URL:-http://grafana:3000/monitor/api/health}"

# 計測窓と合否判定の閾値
PROM_WINDOW="${PROM_WINDOW:-5m}"
LOOKBACK_SECONDS="${LOOKBACK_SECONDS:-900}"
SLO_THRESHOLD_PERCENT="${SLO_THRESHOLD_PERCENT:-99.0}"
P99_THRESHOLD_MS="${P99_THRESHOLD_MS:-500.0}"
MAX_LOG_LINES="${MAX_LOG_LINES:-10}"
MAX_TRACES="${MAX_TRACES:-5}"
CURL_TIMEOUT="${CURL_TIMEOUT:-4}"

DEFAULT_LOKI_QUERY='{service_name=~".+"} |~ "(?i)(error|warn|panic|fatal|exception|status=5[0-9][0-9])" != "error_rate"'
DEFAULT_TEMPO_QUERY='{ status = error || duration > 500ms }'
LOKI_LOGQL="${LOKI_LOGQL:-${DEFAULT_LOKI_QUERY}}"
TEMPO_TRACEQL="${TEMPO_TRACEQL:-${DEFAULT_TEMPO_QUERY}}"

STRICT_MODE="false"
SKIP_DIRECT="false"
OUTPUT_FILE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --strict)
      STRICT_MODE="true"
      shift
      ;;
    --skip-direct)
      SKIP_DIRECT="true"
      shift
      ;;
    --output)
      OUTPUT_FILE="${2:-}"
      shift 2
      ;;
    *)
      printf 'Usage: %s [--strict] [--skip-direct] [--output <file>]\n' "$0" >&2
      exit 2
      ;;
  esac
done

is_number() {
  case "$1" in
    ""|"N/A"|"NaN"|"+Inf"|"-Inf"|"ERR") return 1 ;;
    *) return 0 ;;
  esac
}

format_num() {
  local val="$1"
  if is_number "${val}"; then
    awk -v v="${val}" 'BEGIN { printf "%.2f", v + 0 }'
  else
    printf '%s' "${val:-N/A}"
  fi
}

is_lt() {
  awk -v a="$1" -v b="$2" 'BEGIN { exit !((a + 0) < (b + 0)) }'
}

is_gt() {
  awk -v a="$1" -v b="$2" 'BEGIN { exit !((a + 0) > (b + 0)) }'
}

prom_query() {
  local expr="$1"
  curl -fsS --max-time "${CURL_TIMEOUT}" --get \
    --data-urlencode "query=${expr}" \
    "${PROMETHEUS_URL}/api/v1/query" 2>/dev/null \
    | jq -r '.data.result[0].value[1] // "N/A"' 2>/dev/null || printf 'ERR'
}

generate_report() {
  local reasons=()
  local now_sec start_sec start_ns end_ns
  now_sec=$(date +%s)
  start_sec=$((now_sec - LOOKBACK_SECONDS))
  start_ns="${start_sec}000000000"
  end_ns="${now_sec}000000000"

  printf '=== AIOPS OBSERVABILITY SUMMARY ===\n'
  printf 'timestamp_utc=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  printf 'window=%s (logs/traces lookback=%ss)\n\n' "${PROM_WINDOW}" "${LOOKBACK_SECONDS}"

  # 1. 疎通確認
  printf '[1. ENDPOINT PROBES]\n'
  run_probe() {
    local name="$1"
    shift
    local res code lat
    res=$(curl -sS -o /dev/null -w "%{http_code} %{time_total}" \
      --max-time "${CURL_TIMEOUT}" \
      -A "portfolio-aiops-diagnose/1.0" \
      "$@" 2>/dev/null || printf ' ERR 0' && printf ' OK 0')
    # echo "res: ${res}"
    code=$(printf '%s' "${res}" | awk '{print $1}')
    lat=$(printf '%s' "${res}" | awk '{print $2}')
    rc=$(printf '%s' "${res}" | awk '{print $3}')
    printf '%s: status=%s latency_s=%s curl_exit_code=%s\n' "${name}" "${code}" "${lat}" "${rc}"
    case "${code}" in
      2??|3??) ;;
      *) reasons+=("probe_failed(${name}:${code})") ;;
    esac
  }

  if [ "${SKIP_DIRECT}" != "true" ]; then
    run_probe "direct_envoy" "${ENVOY_DIRECT_URL}"
    run_probe "direct_frontend" "${FRONTEND_DIRECT_URL}"
    run_probe "direct_backend" "${BACKEND_DIRECT_URL}"
    run_probe "direct_grafana" "${GRAFANA_DIRECT_URL}"
  fi
  run_probe "via_envoy_frontend" "${ENVOY_BASE_URL}/__health/front"
  run_probe "via_envoy_backend" -H "X-Portfolio-Client: fe-spa" "${ENVOY_BASE_URL}/__health/backend"
  run_probe "via_envoy_grafana" "${ENVOY_BASE_URL}/monitor/api/health"
  printf '\n'

  # 2. Prometheus SLI / SLO・P99・5xx
  printf '[2. SLI / SLO METRICS (threshold: slo>=%s%%, p99<=%sms)]\n' "${SLO_THRESHOLD_PERCENT}" "${P99_THRESHOLD_MS}"

  local down_targets
  down_targets=$(curl -fsS --max-time "${CURL_TIMEOUT}" --get \
    --data-urlencode 'query=up == 0' "${PROMETHEUS_URL}/api/v1/query" 2>/dev/null \
      | jq -r '[.data.result[]? | "\(.metric.job // "unknown")(\(.metric.instance // "?"))"] | if length == 0 then "none" else join(",") end' 2>/dev/null || printf 'ERR')
  printf 'scrape_down_targets=%s\n' "${down_targets}"
  if [ "${down_targets}" = "ERR" ]; then
    reasons+=("prometheus_unreachable")
  elif [ "${down_targets}" != "none" ]; then
    reasons+=("scrape_target_down(${down_targets})")
  fi

  local ingress_slo_q backend_slo_q ingress_p99_q backend_p99_q ingress_5xx_q backend_5xx_q
  ingress_slo_q="(clamp_min((sum(rate(envoy_http_downstream_rq_time_bucket{envoy_http_conn_manager_prefix=\"ingress_http\",le=\"500\"}[${PROM_WINDOW}]))/(sum(rate(envoy_http_downstream_rq_time_count{envoy_http_conn_manager_prefix=\"ingress_http\"}[${PROM_WINDOW}]))>0))-((sum(rate(envoy_http_downstream_rq_xx{envoy_http_conn_manager_prefix=\"ingress_http\",envoy_response_code_class=\"5\"}[${PROM_WINDOW}]))/(sum(rate(envoy_http_downstream_rq_xx{envoy_http_conn_manager_prefix=\"ingress_http\"}[${PROM_WINDOW}]))>0)) or vector(0)),0)*100) or vector(100)"
  backend_slo_q="(clamp_min((sum(rate(envoy_cluster_upstream_rq_time_bucket{envoy_cluster_name=\"backend_service\",le=\"500\"}[${PROM_WINDOW}]))/(sum(rate(envoy_cluster_upstream_rq_time_count{envoy_cluster_name=\"backend_service\"}[${PROM_WINDOW}]))>0))-((sum(rate(envoy_cluster_upstream_rq_xx{envoy_cluster_name=\"backend_service\",envoy_response_code_class=\"5\"}[${PROM_WINDOW}]))/(sum(rate(envoy_cluster_upstream_rq_xx{envoy_cluster_name=\"backend_service\"}[${PROM_WINDOW}]))>0)) or vector(0)),0)*100) or vector(100)"
  ingress_p99_q="histogram_quantile(0.99, sum by (le) (rate(envoy_http_downstream_rq_time_bucket{envoy_http_conn_manager_prefix=\"ingress_http\"}[${PROM_WINDOW}])))"
  backend_p99_q="histogram_quantile(0.99, sum by (le) (rate(envoy_cluster_upstream_rq_time_bucket{envoy_cluster_name=\"backend_service\"}[${PROM_WINDOW}])))"
  ingress_5xx_q="((sum(rate(envoy_http_downstream_rq_xx{envoy_http_conn_manager_prefix=\"ingress_http\",envoy_response_code_class=\"5\"}[${PROM_WINDOW}]))/(sum(rate(envoy_http_downstream_rq_xx{envoy_http_conn_manager_prefix=\"ingress_http\"}[${PROM_WINDOW}]))>0))*100) or vector(0)"
  backend_5xx_q="((sum(rate(envoy_cluster_upstream_rq_xx{envoy_cluster_name=\"backend_service\",envoy_response_code_class=\"5\"}[${PROM_WINDOW}]))/(sum(rate(envoy_cluster_upstream_rq_xx{envoy_cluster_name=\"backend_service\"}[${PROM_WINDOW}]))>0))*100) or vector(0)"

  local raw_in_slo raw_in_p99 raw_in_5xx raw_be_slo raw_be_p99 raw_be_5xx
  raw_in_slo=$(prom_query "${ingress_slo_q}")
  raw_in_p99=$(prom_query "${ingress_p99_q}")
  raw_in_5xx=$(prom_query "${ingress_5xx_q}")
  raw_be_slo=$(prom_query "${backend_slo_q}")
  raw_be_p99=$(prom_query "${backend_p99_q}")
  raw_be_5xx=$(prom_query "${backend_5xx_q}")

  printf 'ingress_slo_percent=%s\n' "$(format_num "${raw_in_slo}")"
  printf 'ingress_p99_ms=%s\n' "$(format_num "${raw_in_p99}")"
  printf 'ingress_5xx_rate_percent=%s\n' "$(format_num "${raw_in_5xx}")"
  printf 'backend_slo_percent=%s\n' "$(format_num "${raw_be_slo}")"
  printf 'backend_p99_ms=%s\n' "$(format_num "${raw_be_p99}")"
  printf 'backend_5xx_rate_percent=%s\n\n' "$(format_num "${raw_be_5xx}")"

  if is_number "${raw_in_slo}" && is_lt "${raw_in_slo}" "${SLO_THRESHOLD_PERCENT}"; then
    reasons+=("ingress_slo_low($(format_num "${raw_in_slo}")%<${SLO_THRESHOLD_PERCENT}%)")
  fi
  if is_number "${raw_be_slo}" && is_lt "${raw_be_slo}" "${SLO_THRESHOLD_PERCENT}"; then
    reasons+=("backend_slo_low($(format_num "${raw_be_slo}")%<${SLO_THRESHOLD_PERCENT}%)")
  fi
  if is_number "${raw_in_p99}" && is_gt "${raw_in_p99}" "${P99_THRESHOLD_MS}"; then
    reasons+=("ingress_p99_high($(format_num "${raw_in_p99}")ms>${P99_THRESHOLD_MS}ms)")
  fi
  if is_number "${raw_be_p99}" && is_gt "${raw_be_p99}" "${P99_THRESHOLD_MS}"; then
    reasons+=("backend_p99_high($(format_num "${raw_be_p99}")ms>${P99_THRESHOLD_MS}ms)")
  fi
  if is_number "${raw_be_5xx}" && is_gt "${raw_be_5xx}" "0"; then
    reasons+=("backend_5xx_detected($(format_num "${raw_be_5xx}")%)")
  fi

  # 3. Loki エラー・警告ログ
  printf '[3. RECENT ERROR/WARN LOGS (max %s)]\n' "${MAX_LOG_LINES}"
  local loki_raw loki_lines
  loki_raw=$(curl -fsS --max-time "${CURL_TIMEOUT}" --get \
    --data-urlencode "query=${LOKI_LOGQL}" \
    --data-urlencode "start=${start_ns}" \
    --data-urlencode "end=${end_ns}" --data-urlencode "limit=50" \
    --data-urlencode "direction=backward" "${LOKI_URL}/loki/api/v1/query_range" || true)

  if [ -z "${loki_raw}" ]; then
    printf 'loki_unreachable\n\n'
  else
    loki_lines=$(printf '%s' "${loki_raw}" \
      | jq -r '
          .data.result[]?
          | (.stream.service_name // .stream.job // "unknown") as $svc
          | .values[]?
          | "[\($svc)] " + (.[1] | gsub("[\\r\\n\\t]+"; " "))
        ' 2>/dev/null \
      | sed -E 's/[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:?[0-9]{2})?/<TS>/g' \
      | cut -c1-180 \
      | awk -v max="${MAX_LOG_LINES}" '
          {
            if (!($0 in count)) {
              order[++n] = $0
            }
            count[$0]++
          }
          END {
            if (n == 0) {
              print "none"
            } else {
              limit = (n < max ? n : max)
              for (i = 1; i <= limit; i++) {
                line = order[i]
                printf "(x%d) %s\n", count[line], line
              }
            }
          }
        ')
    printf '%s\n\n' "${loki_lines:-none}"
  fi

  # 4. Tempo 遅延・エラートレース
  printf '[4. SLOW OR ERROR TRACES (>500ms or error, max %s)]\n' "${MAX_TRACES}"
  local tempo_raw tempo_lines
  tempo_raw=$(curl -fsS --max-time "${CURL_TIMEOUT}" --get \
    --data-urlencode "q=${TEMPO_TRACEQL}" \
    --data-urlencode "start=${start_sec}" \
    --data-urlencode "end=${now_sec}" \
    --data-urlencode "limit=${MAX_TRACES}" \
    "${TEMPO_URL}/api/search" 2>/dev/null || true)

  if [ -z "${tempo_raw}" ]; then
    printf 'tempo_unreachable\n\n'
  else
    tempo_lines=$(printf '%s' "${tempo_raw}" \
      | jq -r '
          if ((.traces // []) | length) == 0 then
            "none"
          else
            .traces[] | "- trace_id=\(.traceID) service=\(.rootServiceName // "unknown") op=\(.rootTraceName // "unknown") duration_ms=\(.durationMs // "-")"
          end
        ' 2>/dev/null || printf 'none')
    printf '%s\n\n' "${tempo_lines}"
  fi

  # 5. 総合判定
  printf '[5. VERDICT]\n'
  if [ "${#reasons[@]}" -eq 0 ]; then
    printf 'DIAGNOSE_STATUS=OK\n'
    printf 'DEGRADED_REASONS=none\n'
  else
    local joined
    joined=$(IFS=,; printf '%s' "${reasons[*]}")
    printf 'DIAGNOSE_STATUS=DEGRADED\n'
    printf 'DEGRADED_REASONS=%s\n' "${joined}"
  fi
}

REPORT=$(generate_report)
printf '%s\n' "${REPORT}"

if [ -n "${OUTPUT_FILE}" ]; then
  mkdir -p "$(dirname "${OUTPUT_FILE}")"
  printf '%s\n' "${REPORT}" > "${OUTPUT_FILE}"
fi

if [ "${STRICT_MODE}" = "true" ] && printf '%s\n' "${REPORT}" | grep -q '^DIAGNOSE_STATUS=DEGRADED$'; then
  exit 1
fi

exit 0
