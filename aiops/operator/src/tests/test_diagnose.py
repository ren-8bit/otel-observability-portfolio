from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import respx

from aiops_flow.config import AiopsSettings
from aiops_flow.diagnose import run_diagnose
from aiops_flow.main import main


def _register_healthy_endpoints(router: respx.MockRouter) -> None:
    for url in [
        "http://envoy:9901/ready",
        "http://frontend:80/healthz",
        "http://backend:8080/api/health",
        "http://grafana:3000/monitor/api/health",
        "http://envoy:8080/",
        "http://envoy:8080/api/health",
        "http://envoy:8080/monitor/api/health",
    ]:
        router.get(url).mock(return_value=httpx.Response(200))


def _prom_response(value: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"status": "success", "data": {"result": [{"value": [1700000000, value]}]}},
    )


def _register_prom_handler(
    router: respx.MockRouter,
    *,
    down_targets: list[dict] | None = None,
    ingress_slo: str = "99.8",
    backend_slo: str = "99.9",
    ingress_p99: str = "120.5",
    backend_p99: str = "85.2",
    ingress_5xx: str = "0",
    backend_5xx: str = "0",
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("query", "")
        if q == "up == 0":
            return httpx.Response(
                200,
                json={"status": "success", "data": {"result": down_targets or []}},
            )
        if "histogram_quantile" in q and "ingress_http" in q:
            return _prom_response(ingress_p99)
        if "histogram_quantile" in q and "backend_service" in q:
            return _prom_response(backend_p99)
        if "clamp_min" in q and "ingress_http" in q:
            return _prom_response(ingress_slo)
        if "clamp_min" in q and "backend_service" in q:
            return _prom_response(backend_slo)
        if "ingress_http" in q:
            return _prom_response(ingress_5xx)
        return _prom_response(backend_5xx)

    router.get("http://prometheus:9090/api/v1/query").mock(side_effect=_handler)


def test_run_diagnose_healthy_and_log_deduplication(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    _register_healthy_endpoints(mock_external_http)
    _register_prom_handler(mock_external_http)

    mock_external_http.get("http://loki:3100/loki/api/v1/query_range").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "result": [
                        {
                            "stream": {"service_name": "backend"},
                            "values": [
                                ["1700000002000000000", "2026-12-31T10:00:01Z WARN slow query"],
                                ["1700000001000000000", "2026-12-31T09:59:59Z WARN slow query"],
                            ],
                        }
                    ]
                }
            },
        )
    )
    mock_external_http.get("http://tempo:3200/api/search").mock(
        return_value=httpx.Response(200, json={"traces": []})
    )

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(tmp_path)})
    out_file = tmp_path / "loopdev" / "diagnose-latest.log"
    report = run_diagnose(
        cfg,
        output_path=out_file,
        now=datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc),
    )

    assert report.status == "OK"
    assert report.degraded_reasons == []
    assert len(report.logs) == 1
    assert report.logs[0].count == 2
    assert report.logs[0].message == "[backend] <TS> WARN slow query"

    saved = out_file.read_text(encoding="utf-8")
    assert "DIAGNOSE_STATUS=OK" in saved
    assert "(x2) [backend] <TS> WARN slow query" in saved


def test_run_diagnose_degraded_and_cli_strict_exit_code(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
    monkeypatch,
) -> None:
    _register_healthy_endpoints(mock_external_http)
    mock_external_http.get("http://envoy:8080/api/health").mock(
        return_value=httpx.Response(503)
    )
    _register_prom_handler(
        mock_external_http,
        down_targets=[{"metric": {"job": "backend", "instance": "backend:8080"}}],
        backend_slo="95.0",
        backend_p99="620.0",
        backend_5xx="2.5",
    )
    mock_external_http.get("http://loki:3100/loki/api/v1/query_range").mock(
        return_value=httpx.Response(200, json={"data": {"result": []}})
    )
    mock_external_http.get("http://tempo:3200/api/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "traces": [
                    {
                        "traceID": "abc123",
                        "rootServiceName": "backend",
                        "rootTraceName": "GET /api/items",
                        "durationMs": 740,
                    }
                ]
            },
        )
    )

    monkeypatch.setenv("WORKSPACE_DIR", str(tmp_path))
    out_file = tmp_path / "diag.txt"
    code = main(["diagnose", "--strict", "--output", str(out_file)])

    assert code == 1
    text = out_file.read_text(encoding="utf-8")
    assert "DIAGNOSE_STATUS=DEGRADED" in text
    assert "probe_failed(via_envoy_backend:503)" in text
    assert "scrape_target_down(backend(backend:8080))" in text
    assert "backend_slo_low(95.00%<99.0%)" in text
    assert "backend_p99_high(620.00ms>500.0ms)" in text
    assert "backend_5xx_detected(2.50%)" in text
    assert "trace_id=abc123" in text


def test_run_diagnose_handles_unreachable_backends(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    _register_healthy_endpoints(mock_external_http)
    mock_external_http.get("http://prometheus:9090/api/v1/query").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    mock_external_http.get("http://loki:3100/loki/api/v1/query_range").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    mock_external_http.get("http://tempo:3200/api/search").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(tmp_path)})
    report = run_diagnose(cfg)

    assert report.status == "DEGRADED"
    assert "prometheus_unreachable" in report.degraded_reasons
    assert report.logs_unreachable is True
    assert report.traces_unreachable is True
    summary = report.to_summary_text()
    assert "loki_unreachable" in summary
    assert "tempo_unreachable" in summary
