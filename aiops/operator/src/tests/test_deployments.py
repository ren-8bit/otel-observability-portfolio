from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from aiops_flow.config import AiopsSettings
from aiops_flow.deployments import build_deployments, ui_loopdev_task_flow
from aiops_flow.flows import cleanup_flow, diagnose_flow


def test_build_deployments_registers_expected_specs() -> None:
    deployments = build_deployments()
    by_name = {dep.name: dep for dep in deployments}

    assert set(by_name.keys()) == {
        "diagnose-hourly",
        "loopdev-task",
        "loopdev-auto",
        "cleanup-weekly",
    }

    assert by_name["diagnose-hourly"].paused is False
    assert len(by_name["diagnose-hourly"].schedules) == 1

    assert by_name["loopdev-task"].schedules == []

    # 自動修復と週次整理は誤発火防止のため初期状態で一時停止になっていること
    assert by_name["loopdev-auto"].paused is True
    assert len(by_name["loopdev-auto"].schedules) == 1
    assert by_name["cleanup-weekly"].paused is True
    assert len(by_name["cleanup-weekly"].schedules) == 1


def test_ui_loopdev_task_flow_rejects_blank_input() -> None:
    with pytest.raises(ValueError, match="task_input"):
        ui_loopdev_task_flow(task_input="   ")


def test_diagnose_flow_runs_and_writes_latest_file(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    for url in [
        "http://envoy:9901/ready",
        "http://frontend:80/healthz",
        "http://backend:8080/api/health",
        "http://grafana:3000/monitor/api/health",
        "http://envoy:8080/",
        "http://envoy:8080/api/health",
        "http://envoy:8080/monitor/api/health",
    ]:
        mock_external_http.get(url).mock(return_value=httpx.Response(200))

    mock_external_http.get("http://prometheus:9090/api/v1/query").mock(
        return_value=httpx.Response(200, json={"status": "success", "data": {"result": []}})
    )
    mock_external_http.get("http://loki:3100/loki/api/v1/query_range").mock(
        return_value=httpx.Response(200, json={"data": {"result": []}})
    )
    mock_external_http.get("http://tempo:3200/api/search").mock(
        return_value=httpx.Response(200, json={"traces": []})
    )

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(tmp_path)})
    report = diagnose_flow(skip_direct=False, prom_window="2m", settings=cfg)

    assert report.status == "OK"
    assert (cfg.state_dir / "diagnose-latest.txt").is_file()


def test_cleanup_flow_dry_run_preserves_directories(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    target = ws / "loopdev"
    (target / "20270101010000").mkdir(parents=True)
    (target / "20270101020000").mkdir(parents=True)

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    summary = cleanup_flow(
        keep_count=1,
        dry_run=True,
        clean_dirs=True,
        clean_branches=False,
        settings=cfg,
    )

    assert summary.dry_run is True
    assert summary.directories is not None
    assert len(summary.directories.deleted) == 1
    assert (target / "20270101010000").is_dir()
