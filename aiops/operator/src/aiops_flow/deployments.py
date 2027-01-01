from __future__ import annotations

from prefect import flow, serve
from prefect.deployments.runner import RunnerDeployment

from aiops_flow.cleanup import CleanupSummary
from aiops_flow.flows import (
    LoopdevRunResult,
    cleanup_flow,
    diagnose_flow,
    loopdev_flow,
)
from aiops_flow.models import DiagnoseReport


@flow(name="ui-diagnose", log_prints=False)
def ui_diagnose_flow(
    skip_direct: bool = False,
    prom_window: str = "5m",
) -> DiagnoseReport:
    return diagnose_flow(skip_direct=skip_direct, prom_window=prom_window)


@flow(name="ui-loopdev-task", log_prints=False)
def ui_loopdev_task_flow(task_input: str) -> LoopdevRunResult:
    cleaned = task_input.strip()
    if not cleaned:
        raise ValueError("task_input に実行する課題を入力してください。")
    return loopdev_flow(task_input=cleaned, auto=False)


@flow(name="ui-loopdev-auto", log_prints=False)
def ui_loopdev_auto_flow() -> LoopdevRunResult:
    return loopdev_flow(auto=True)


@flow(name="ui-cleanup", log_prints=False)
def ui_cleanup_flow(
    keep_count: int = 5,
    dry_run: bool = True,
    clean_dirs: bool = True,
    clean_branches: bool = True,
) -> CleanupSummary:
    return cleanup_flow(
        keep_count=keep_count,
        dry_run=dry_run,
        clean_dirs=clean_dirs,
        clean_branches=clean_branches,
    )


def build_deployments() -> list[RunnerDeployment]:
    return [
        ui_diagnose_flow.to_deployment(
            name="diagnose-hourly",
            description="Prometheus / Loki / Tempo の観測サマリーを毎時収集し Artifact に記録する。",
            tags=["aiops", "observability", "scheduled"],
            parameters={"skip_direct": False, "prom_window": "5m"},
            cron="0 * * * *",
            paused=False,
        ),
        ui_loopdev_task_flow.to_deployment(
            name="loopdev-task",
            description="UI から課題テキストを指定して LoopDev 反復フローを手動実行する。",
            tags=["aiops", "loopdev", "manual"],
            parameters={"task_input": ""},
        ),
        ui_loopdev_auto_flow.to_deployment(
            name="loopdev-auto",
            description="観測サマリーが DEGRADED のときのみ自動修復を実行する（既定は一時停止）。",
            tags=["aiops", "loopdev", "auto"],
            cron="*/30 * * * *",
            paused=True,
        ),
        ui_cleanup_flow.to_deployment(
            name="cleanup-weekly",
            description="古いログディレクトリと作業ブランチを整理する（既定は dry-run かつ一時停止）。",
            tags=["aiops", "maintenance"],
            parameters={
                "keep_count": 5,
                "dry_run": True,
                "clean_dirs": True,
                "clean_branches": True,
            },
            cron="0 3 * * 0",
            paused=True,
        ),
    ]


def serve_deployments(*, limit: int = 1, pause_on_shutdown: bool = True) -> None:
    deployments = build_deployments()
    serve(
        *deployments,
        limit=limit,
        pause_on_shutdown=pause_on_shutdown,
    )
