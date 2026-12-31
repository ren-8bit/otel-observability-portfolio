from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import time

import httpx

from aiops_flow.config import AiopsSettings
from aiops_flow.models import (
    DiagnoseReport,
    LogSummaryEntry,
    ProbeResult,
    SloMetrics,
    TraceSummaryEntry,
)

DEFAULT_LOKI_LOGQL = (
    '{service_name=~".+"} '
    '|~ "(?i)(error|warn|panic|fatal|exception|status=5[0-9]{2})" '
    '!= "error_rate"'
)
DEFAULT_TEMPO_TRACEQL = "{ status = error || duration > 500ms }"

_ISO_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
_WHITESPACE_RE = re.compile(r"[\r\n\t]+")


def _parse_prom_float(raw: object) -> float | None:
    if raw is None:
        return None
    try:
        val = float(str(raw))
    except ValueError:
        return None
    if math.isnan(val) or math.isinf(val):
        return None
    return val


def _build_prom_queries(window: str) -> dict[str, str]:
    return {
        "ingress_slo": (
            f'(clamp_min((sum(rate(envoy_http_downstream_rq_time_bucket{{envoy_http_conn_manager_prefix="ingress_http",le="500"}}[{window}]))'
            f'/(sum(rate(envoy_http_downstream_rq_time_count{{envoy_http_conn_manager_prefix="ingress_http"}}[{window}]))>0))'
            f'-((sum(rate(envoy_http_downstream_rq_xx{{envoy_http_conn_manager_prefix="ingress_http",envoy_response_code_class="5"}}[{window}]))'
            f'/(sum(rate(envoy_http_downstream_rq_xx{{envoy_http_conn_manager_prefix="ingress_http"}}[{window}]))>0)) or vector(0)),0)*100) or vector(100)'
        ),
        "backend_slo": (
            f'(clamp_min((sum(rate(envoy_cluster_upstream_rq_time_bucket{{envoy_cluster_name="backend_service",le="500"}}[{window}]))'
            f'/(sum(rate(envoy_cluster_upstream_rq_time_count{{envoy_cluster_name="backend_service"}}[{window}]))>0))'
            f'-((sum(rate(envoy_cluster_upstream_rq_xx{{envoy_cluster_name="backend_service",envoy_response_code_class="5"}}[{window}]))'
            f'/(sum(rate(envoy_cluster_upstream_rq_xx{{envoy_cluster_name="backend_service"}}[{window}]))>0)) or vector(0)),0)*100) or vector(100)'
        ),
        "ingress_p99": (
            f'histogram_quantile(0.99, sum by (le) (rate(envoy_http_downstream_rq_time_bucket{{envoy_http_conn_manager_prefix="ingress_http"}}[{window}])))'
        ),
        "backend_p99": (
            f'histogram_quantile(0.99, sum by (le) (rate(envoy_cluster_upstream_rq_time_bucket{{envoy_cluster_name="backend_service"}}[{window}])))'
        ),
        "ingress_5xx": (
            f'((sum(rate(envoy_http_downstream_rq_xx{{envoy_http_conn_manager_prefix="ingress_http",envoy_response_code_class="5"}}[{window}]))'
            f'/(sum(rate(envoy_http_downstream_rq_xx{{envoy_http_conn_manager_prefix="ingress_http"}}[{window}]))>0))*100) or vector(0)'
        ),
        "backend_5xx": (
            f'((sum(rate(envoy_cluster_upstream_rq_xx{{envoy_cluster_name="backend_service",envoy_response_code_class="5"}}[{window}]))'
            f'/(sum(rate(envoy_cluster_upstream_rq_xx{{envoy_cluster_name="backend_service"}}[{window}]))>0))*100) or vector(0)'
        ),
    }


def _collect_probes(
    client: httpx.Client,
    settings: AiopsSettings,
    skip_direct: bool,
) -> list[ProbeResult]:
    envoy_base = settings.envoy_base_url.rstrip("/")
    targets: list[tuple[str, str, dict[str, str]]] = []
    if not skip_direct:
        targets.extend(
            [
                ("direct_envoy", settings.envoy_direct_url, {}),
                ("direct_frontend", settings.frontend_direct_url, {}),
                ("direct_backend", settings.backend_direct_url, {}),
                ("direct_grafana", settings.grafana_direct_url, {}),
            ]
        )
    targets.extend(
        [
            ("via_envoy_frontend", f"{envoy_base}/", {}),
            (
                "via_envoy_backend",
                f"{envoy_base}/api/health",
                {"X-Portfolio-Client": "fe-spa"},
            ),
            ("via_envoy_grafana", f"{envoy_base}/monitor/api/health", {}),
        ]
    )

    results: list[ProbeResult] = []
    for name, url, extra_headers in targets:
        headers = {"User-Agent": "portfolio-aiops-diagnose/2.0", **extra_headers}
        start = time.perf_counter()
        try:
            resp = client.get(url, headers=headers)
            elapsed = time.perf_counter() - start
            ok = 200 <= resp.status_code < 400
            results.append(
                ProbeResult(
                    name=name,
                    status_code=str(resp.status_code),
                    latency_sec=elapsed,
                    ok=ok,
                )
            )
        except httpx.HTTPError:
            elapsed = time.perf_counter() - start
            results.append(
                ProbeResult(
                    name=name,
                    status_code="ERR",
                    latency_sec=elapsed,
                    ok=False,
                )
            )
    return results


def _query_prometheus_raw(
    client: httpx.Client,
    prom_url: str,
    expr: str,
) -> tuple[bool, list[dict]]:
    try:
        resp = client.get(
            f"{prom_url.rstrip('/')}/api/v1/query",
            params={"query": expr},
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return False, []

    data = payload.get("data") if isinstance(payload, dict) else None
    result = data.get("result") if isinstance(data, dict) else None
    if not isinstance(result, list):
        return True, []
    return True, result


def _collect_metrics(client: httpx.Client, settings: AiopsSettings) -> SloMetrics:
    ok_up, up_rows = _query_prometheus_raw(client, settings.prometheus_url, "up == 0")
    if not ok_up:
        return SloMetrics(prometheus_unreachable=True)

    down_targets: list[str] = []
    for row in up_rows:
        metric = row.get("metric", {}) if isinstance(row, dict) else {}
        job = metric.get("job", "unknown")
        instance = metric.get("instance", "?")
        down_targets.append(f"{job}({instance})")

    queries = _build_prom_queries(settings.prom_window)
    values: dict[str, float | None] = {}
    for key, expr in queries.items():
        ok, rows = _query_prometheus_raw(client, settings.prometheus_url, expr)
        if not ok or not rows:
            values[key] = None
            continue
        raw_pair = rows[0].get("value") if isinstance(rows[0], dict) else None
        if isinstance(raw_pair, list) and len(raw_pair) >= 2:
            values[key] = _parse_prom_float(raw_pair[1])
        else:
            values[key] = None

    return SloMetrics(
        prometheus_unreachable=False,
        scrape_down_targets=down_targets,
        ingress_slo_percent=values["ingress_slo"],
        ingress_p99_ms=values["ingress_p99"],
        ingress_5xx_rate_percent=values["ingress_5xx"],
        backend_slo_percent=values["backend_slo"],
        backend_p99_ms=values["backend_p99"],
        backend_5xx_rate_percent=values["backend_5xx"],
    )


def _normalize_log_line(service: str, raw_line: str) -> str:
    collapsed = _WHITESPACE_RE.sub(" ", raw_line).strip()
    masked = _ISO_TS_RE.sub("<TS>", collapsed)
    return f"[{service}] {masked}"[:180]


def _collect_logs(
    client: httpx.Client,
    settings: AiopsSettings,
    start_sec: int,
    end_sec: int,
) -> tuple[bool, list[LogSummaryEntry]]:
    try:
        resp = client.get(
            f"{settings.loki_url.rstrip('/')}/loki/api/v1/query_range",
            params={
                "query": DEFAULT_LOKI_LOGQL,
                "start": f"{start_sec}000000000",
                "end": f"{end_sec}000000000",
                "limit": "50",
                "direction": "backward",
            },
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return True, []

    counts: OrderedDict[str, int] = OrderedDict()
    streams = payload.get("data", {}).get("result", []) if isinstance(payload, dict) else []
    for stream_obj in streams:
        if not isinstance(stream_obj, dict):
            continue
        stream = stream_obj.get("stream", {}) or {}
        service = str(stream.get("service_name") or stream.get("job") or "unknown")
        for pair in stream_obj.get("values", []) or []:
            if not isinstance(pair, list) or len(pair) < 2:
                continue
            normalized = _normalize_log_line(service, str(pair[1]))
            counts[normalized] = counts.get(normalized, 0) + 1

    entries = [
        LogSummaryEntry(count=cnt, message=msg)
        for msg, cnt in list(counts.items())[: settings.max_log_lines]
    ]
    return False, entries


def _collect_traces(
    client: httpx.Client,
    settings: AiopsSettings,
    start_sec: int,
    end_sec: int,
) -> tuple[bool, list[TraceSummaryEntry]]:
    try:
        resp = client.get(
            f"{settings.tempo_url.rstrip('/')}/api/search",
            params={
                "q": DEFAULT_TEMPO_TRACEQL,
                "start": str(start_sec),
                "end": str(end_sec),
                "limit": str(settings.max_traces),
            },
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return True, []

    raw_traces = payload.get("traces", []) if isinstance(payload, dict) else []
    entries: list[TraceSummaryEntry] = []
    for item in raw_traces[: settings.max_traces]:
        if not isinstance(item, dict):
            continue
        duration = item.get("durationMs")
        entries.append(
            TraceSummaryEntry(
                trace_id=str(item.get("traceID", "unknown")),
                service=str(item.get("rootServiceName") or "unknown"),
                operation=str(item.get("rootTraceName") or "unknown"),
                duration_ms="-" if duration is None else str(duration),
            )
        )
    return False, entries


def _evaluate_reasons(
    probes: list[ProbeResult],
    metrics: SloMetrics,
    settings: AiopsSettings,
) -> list[str]:
    reasons: list[str] = []
    for probe in probes:
        if not probe.ok:
            reasons.append(f"probe_failed({probe.name}:{probe.status_code})")

    if metrics.prometheus_unreachable:
        reasons.append("prometheus_unreachable")
    elif metrics.scrape_down_targets:
        down_csv = ",".join(metrics.scrape_down_targets)
        reasons.append(f"scrape_target_down({down_csv})")

    if (
        metrics.ingress_slo_percent is not None
        and metrics.ingress_slo_percent < settings.slo_threshold_percent
    ):
        reasons.append(
            f"ingress_slo_low({metrics.ingress_slo_percent:.2f}%<{settings.slo_threshold_percent}%)"
        )
    if (
        metrics.backend_slo_percent is not None
        and metrics.backend_slo_percent < settings.slo_threshold_percent
    ):
        reasons.append(
            f"backend_slo_low({metrics.backend_slo_percent:.2f}%<{settings.slo_threshold_percent}%)"
        )
    if (
        metrics.ingress_p99_ms is not None
        and metrics.ingress_p99_ms > settings.p99_threshold_ms
    ):
        reasons.append(
            f"ingress_p99_high({metrics.ingress_p99_ms:.2f}ms>{settings.p99_threshold_ms}ms)"
        )
    if (
        metrics.backend_p99_ms is not None
        and metrics.backend_p99_ms > settings.p99_threshold_ms
    ):
        reasons.append(
            f"backend_p99_high({metrics.backend_p99_ms:.2f}ms>{settings.p99_threshold_ms}ms)"
        )
    if (
        metrics.backend_5xx_rate_percent is not None
        and metrics.backend_5xx_rate_percent > 0.0
    ):
        reasons.append(f"backend_5xx_detected({metrics.backend_5xx_rate_percent:.2f}%)")

    return reasons


def run_diagnose(
    settings: AiopsSettings,
    *,
    skip_direct: bool = False,
    output_path: Path | None = None,
    now: datetime | None = None,
) -> DiagnoseReport:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    end_sec = int(current.timestamp())
    start_sec = end_sec - settings.lookback_seconds

    with httpx.Client(timeout=settings.http_timeout_sec) as client:
        probes = _collect_probes(client, settings, skip_direct=skip_direct)
        metrics = _collect_metrics(client, settings)
        logs_unreachable, logs = _collect_logs(client, settings, start_sec, end_sec)
        traces_unreachable, traces = _collect_traces(client, settings, start_sec, end_sec)

    reasons = _evaluate_reasons(probes, metrics, settings)
    status = "DEGRADED" if reasons else "OK"

    report = DiagnoseReport(
        timestamp_utc=current.strftime("%Y-%m-%dT%H:%M:%SZ"),
        prom_window=settings.prom_window,
        lookback_seconds=settings.lookback_seconds,
        slo_threshold_percent=settings.slo_threshold_percent,
        p99_threshold_ms=settings.p99_threshold_ms,
        max_log_lines=settings.max_log_lines,
        max_traces=settings.max_traces,
        probes=probes,
        metrics=metrics,
        logs=logs,
        logs_unreachable=logs_unreachable,
        traces=traces,
        traces_unreachable=traces_unreachable,
        status=status,
        degraded_reasons=reasons,
    )

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(report.to_summary_text() + "\n", encoding="utf-8")

    return report
