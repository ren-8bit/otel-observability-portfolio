#!/bin/bash -eu

readonly BASE_PATH="observability/grafana/metrics"

docker exec portfolio-prometheus wget -qO- http://envoy:9901/stats/prometheus | cut -d'{' -f1 | grep -v "#" | sort -u >> "${BASE_PATH}/envoy/stats_prometheus"

exit 0
