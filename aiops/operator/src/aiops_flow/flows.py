from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil
import subprocess

import httpx
from prefect import flow, get_run_logger, task
from pydantic import BaseModel
from prefect.artifacts import create_markdown_artifact

from aiops_flow.claude_runner import (
    ClaudeRunResult,
    VerifyResult,
    build_code_fix_prompt,
    build_doc_sync_prompt,
    run_claude,
    run_unit_verification,
)
from aiops_flow.config import AiopsSettings
from aiops_flow.cleanup import CleanupSummary, run_cleanup
from aiops_flow.diagnose import run_diagnose
from aiops_flow.git_ops import (
    ChangedTargets,
    CommitResult,
    abort_to_orig_branch,
    commit_loopdev_changes,
    detect_changed_targets,
    ensure_clean_worktree,
    ensure_local_exclude,
    get_staged_diff_excerpt,
    get_staged_diff_stat,
    load_state,
    prepare_branch,
    reset_to_ref,
    resolve_rollback_target,
    sanitize_code_fix_tree,
    sanitize_doc_sync_tree,
    save_state,
    stage_code_changes,
)
from aiops_flow.models import DiagnoseReport
from aiops_flow.rebuilder import (
    RebuilderError,
    RebuildResult,
    trigger_rebuild,
    unload_ollama_model,
    warmup_and_wait,
)
class LoopdevRunResult(BaseModel):
    succeeded: bool
    skipped: bool = False
    attempts: int = 0
    branch: str | None = None
    commit_sha: str | None = None
    checkpoint_tag: str | None = None
    last_failure: str | None = None
    message: str = ""


@task(name="check-cli-toolchains")
def check_toolchains_task(claude_bin: str) -> dict[str, str]:
    tools: dict[str, list[str]] = {
        "go": ["go", "version"],
        "node": ["node", "-v"],
        "claude": [claude_bin, "--version"],
        "git": ["git", "--version"],
    }
    results: dict[str, str] = {}
    for name, cmd in tools.items():
        if shutil.which(cmd[0]) is None:
            results[name] = "MISSING"
            continue
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, check=False
        )
        lines = (proc.stdout or proc.stderr).strip().splitlines()
        results[name] = lines[0] if lines else f"EXIT_{proc.returncode}"
    return results


@task(name="check-internal-endpoints")
def check_endpoints_task(urls: dict[str, str], timeout_sec: float) -> dict[str, str]:
    statuses: dict[str, str] = {}
    with httpx.Client(timeout=timeout_sec) as client:
        for name, url in urls.items():
            try:
                resp = client.get(url)
                statuses[name] = str(resp.status_code)
            except httpx.HTTPError:
                statuses[name] = "ERR"
    return statuses


@flow(name="aiops-environment-check", log_prints=False)
def environment_check_flow(
    settings: AiopsSettings | None = None,
    skip_network: bool = False,
) -> dict[str, dict[str, str]]:
    cfg = settings or AiopsSettings.from_env()
    toolchains = check_toolchains_task(cfg.claude_bin)

    endpoints: dict[str, str] = {}
    if not skip_network:
        targets = {
            # "ollama": f"{cfg.ollama_api_url.rstrip('/')}/api/tags",
            "rebuilder": f"{cfg.rebuilder_url.rstrip('/')}/health",
            "prometheus": f"{cfg.prometheus_url.rstrip('/')}/-/ready",
            "loki": f"{cfg.loki_url.rstrip('/')}/ready",
            "tempo": f"{cfg.tempo_url.rstrip('/')}/ready",
            "envoy": cfg.envoy_direct_url,
            "prefect": "http://prefect-server:4200/api/health",
        }
        endpoints = check_endpoints_task(targets, cfg.http_timeout_sec)

    return {"toolchains": toolchains, "endpoints": endpoints}


# --- LoopDev タスク群 ---


@task(name="diagnose-observability")
def diagnose_task(
    settings: AiopsSettings,
    *,
    prom_window: str | None = None,
    output_path: Path | None = None,
) -> DiagnoseReport:
    effective = (
        settings.model_copy(update={"prom_window": prom_window})
        if prom_window
        else settings
    )
    return run_diagnose(effective, output_path=output_path)


@task(name="claude-code-fix")
def code_fix_task(
    settings: AiopsSettings,
    prompt: str,
    attempt: int,
) -> tuple[ClaudeRunResult, list[str], ChangedTargets]:
    try:
        run_res = run_claude(settings, mode="CODE_FIX", prompt=prompt, attempt=attempt)
    finally:
        unload_ollama_model(settings)
    reverted = sanitize_code_fix_tree(settings, attempt=attempt)
    changed = detect_changed_targets(settings)
    return run_res, reverted, changed


@task(name="unit-verification")
def unit_verify_task(
    settings: AiopsSettings,
    changed: ChangedTargets,
    attempt: int,
) -> VerifyResult:
    return run_unit_verification(
        settings,
        check_backend=changed.backend,
        check_frontend=changed.frontend,
        attempt=attempt,
    )


@task(name="rebuilder-apply")
def rebuild_task(
    settings: AiopsSettings,
    targets: list[str],
) -> RebuildResult:
    return trigger_rebuild(settings, targets)


@task(name="claude-doc-sync")
def doc_sync_task(
    settings: AiopsSettings,
    prompt: str,
    attempt: int,
) -> tuple[ClaudeRunResult, list[str]]:
    try:
        run_res = run_claude(settings, mode="DOC_SYNC", prompt=prompt, attempt=attempt)
    finally:
        unload_ollama_model(settings)
    reverted = sanitize_doc_sync_tree(settings, attempt=attempt)
    return run_res, reverted


@task(name="rollback-workspace")
def rollback_workspace_task(
    settings: AiopsSettings,
    target_ref: str,
    *,
    rebuild_containers: bool,
) -> str:
    sha = reset_to_ref(settings, target_ref)
    if rebuild_containers:
        try:
            trigger_rebuild(settings, ["backend", "frontend"])
        except RebuilderError as exc:
            get_run_logger().warning("復旧用リビルドに失敗しました: %s", exc)
    return sha

def _append_run_failure_log(
    settings: AiopsSettings,
    message: str,
    *,
    attempt: int | None = None,
    phase: str = "LOOPDEV",
) -> None:
    """個別ログディレクトリへ削除されない失敗・復元履歴を追記する。"""
    log_dir = settings.effective_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"[{ts}] [attempt={attempt or '-'}] [phase={phase}]\n{message}\n{'=' * 60}\n"

    if attempt is not None:
        with (log_dir / f"failure-attempt-{attempt}.log").open("a", encoding="utf-8") as fp:
            fp.write(entry)
    subprocess.run(["ln", "-sf", "failure-attempt-{attempt}.log", log_dir / f"failure-last.log"], capture_output=True, text=True, check=True, timeout=5)

def _record_failure(
    settings: AiopsSettings,
    message: str,
    *,
    attempt: int | None = None,
    phase: str = "LOOPDEV",
) -> None:
    _append_run_failure_log(settings, message, attempt=attempt, phase=phase)

    settings.state_dir.mkdir(parents=True, exist_ok=True)
    (settings.state_dir / "last-failure.txt").write_text(
        message + "\n",
        encoding="utf-8",
    )
    state = load_state(settings).model_copy(update={"last_failure": message})
    save_state(settings, state)


def _publish_markdown_artifact(
    *,
    key: str,
    markdown: str,
    description: str,
) -> None:
    try:
        create_markdown_artifact(
            key=key,
            markdown=markdown,
            description=description,
        )
    except Exception as exc:  # noqa: BLE001
        get_run_logger().warning("Prefect Artifact (%s) の登録をスキップしました: %s", key, exc)

# --- LoopDev メインフロー・復旧フロー ---

@flow(name="aiops-loopdev", log_prints=False)
def loopdev_flow(
    settings: AiopsSettings | None = None,
    *,
    task_input: str | None = None,
    auto: bool = False,
) -> LoopdevRunResult:
    base_cfg = settings or AiopsSettings.from_env()
    logger = get_run_logger()

    ensure_local_exclude(base_cfg)
    ensure_clean_worktree(base_cfg)

    if base_cfg.run_log_dir is None:
        run_dir = base_cfg.workspace_dir / "loopdev" / datetime.now().strftime("%Y%m%d%H%M%S")
        cfg = base_cfg.model_copy(update={"run_log_dir": run_dir})
    else:
        cfg = base_cfg
    cfg.effective_log_dir.mkdir(parents=True, exist_ok=True)

    init_file_name = "diagnose-initial.log"
    initial_path = cfg.effective_log_dir / init_file_name
    latest_path = cfg.effective_log_dir / "diagnose-latest.log"
    initial_report = diagnose_task(cfg, output_path=initial_path)
    subprocess.run(["ln", "-sf", init_file_name, latest_path], capture_output=True, text=True, check=True, timeout=5)

    _publish_markdown_artifact(
        key="loopdev-diagnose-initial",
        markdown=(
            f"## Initial Diagnose (`{initial_report.status}`)\n\n"
            f"```text\n{initial_report.to_summary_text()}\n```"
        ),
        description=f"Initial diagnose at {initial_report.timestamp_utc}",
    )

    effective_task = (task_input or "").strip()
    if auto:
        if initial_report.status == "OK":
            msg = "DIAGNOSE_STATUS=OK のため、自動修復の対象はありません。"
            logger.info(msg)
            return LoopdevRunResult(succeeded=True, skipped=True, message=msg)
        reasons_str = ",".join(initial_report.degraded_reasons) or "unknown"
        effective_task = (
            f"監視サマリーで検知された異常 ({reasons_str}) の原因を "
            "app/backend または app/frontend から特定して修正し、SLO と疎通を正常化してください。"
        )
    elif not effective_task:
        raise ValueError("task_input が空です。--task または --auto を指定してください。")

    branch, state = prepare_branch(cfg)
    last_good_sha = state.last_good_sha or ""
    latest_summary = initial_report.to_summary_text()
    initial_path.write_text(latest_summary + "\n", encoding="utf-8")

    last_failure_context = ""

    for attempt in range(1, cfg.max_loops + 1):
        logger.info("=== LoopDev Attempt %d / %d ===", attempt, cfg.max_loops)

        # 1. [MODE: CODE_FIX]
        code_prompt = build_code_fix_prompt(
            task_input=effective_task,
            diagnose_summary=latest_summary,
            last_failure_context=last_failure_context,
        )
        run_res, reverted_paths, changed = code_fix_task(cfg, code_prompt, attempt)
        if reverted_paths:
            revert_msg = (
                f"CODE_FIX で許可外パスへの変更を破棄しました: {reverted_paths} "
                f"(詳細: sanitize-code-fix-{attempt}.log)"
            )
            logger.warning(revert_msg)
            _append_run_failure_log(cfg, revert_msg, attempt=attempt, phase="CODE_FIX_SANITIZE")

        if not changed.any_changed:
            detail = (
                "Claude Code がタイムアウトしました。"
                if run_res.timed_out
                else f"Claude Code が許可対象のコード差分を生成しませんでした (exit={run_res.returncode})。"
            )
            reverted_note = (
                f" 破棄された許可外パス: {reverted_paths}。"
                if reverted_paths
                else ""
            )
            last_failure_context = (
                f"{detail}{reverted_note} "
                "README.md ではなく app/backend または app/frontend のソースファイルを直接編集してください。\n"
                f"claude 出力末尾:\n{run_res.output_tail}"
            )
            _record_failure(cfg, last_failure_context, attempt=attempt, phase="CODE_FIX")
            continue

        # 2. 単体検証（go test / npm run build）
        verify_res = unit_verify_task(cfg, changed, attempt)
        if not verify_res.ok:
            last_failure_context = (
                "ビルドまたは単体テストが失敗しました:\n" + verify_res.error_tail
            )
            _record_failure(cfg, last_failure_context, attempt=attempt, phase="UNIT_VERIFY")
            rollback_workspace_task(cfg, last_good_sha, rebuild_containers=False)
            continue

        # 3. rebuilder 経由のコンテナ再ビルド
        try:
            rebuild_task(cfg, changed.rebuild_targets())
        except RebuilderError as exc:
            last_failure_context = f"コンテナ再ビルドに失敗しました:\n{exc}"
            _record_failure(cfg, last_failure_context, attempt=attempt, phase="REBUILD")
            rollback_workspace_task(cfg, last_good_sha, rebuild_containers=True)
            continue

        # 4. ウォームアップとテレメトリ再計測
        warmup_and_wait(cfg)
        attempt_diag_path = cfg.effective_log_dir / f"diagnose-attempt-{attempt}.log"
        after_report = diagnose_task(
            cfg,
            prom_window=cfg.remeasure_prom_window,
            output_path=attempt_diag_path,
        )
        subprocess.run(["ln", "-sf", init_file_name, latest_path], capture_output=True, text=True, check=True, timeout=5)

        if after_report.status == "DEGRADED":
            after_reasons = ",".join(after_report.degraded_reasons) or "unknown"
            last_failure_context = (
                f"コンテナ反映後の再計測で異常 ({after_reasons}) が検知されました:\n"
                f"{latest_summary}"
            )
            _record_failure(cfg, last_failure_context, attempt=attempt, phase="REMEASURE")
            rollback_workspace_task(cfg, last_good_sha, rebuild_containers=True)
            continue

        # 5. 合格コードをステージングして保護し、[MODE: DOC_SYNC] を実行する
        stage_code_changes(cfg)
        if not cfg.skip_doc_sync:
            doc_prompt = build_doc_sync_prompt(
                task_input=effective_task,
                diff_stat=get_staged_diff_stat(cfg),
                diff_excerpt=get_staged_diff_excerpt(cfg, max_lines=120),
                workspace_dir=cfg.workspace_dir,
            )
            doc_res, doc_reverted = doc_sync_task(cfg, doc_prompt, attempt)
            if doc_reverted or doc_res.returncode != 0 or doc_res.timed_out:
                doc_msg = (
                    f"DOC_SYNC 警告/復元: exit={doc_res.returncode}, "
                    f"timed_out={doc_res.timed_out}, reverted={doc_reverted} "
                    f"(詳細: sanitize-doc-sync-{attempt}.log / claude-doc-sync-{attempt}.log)\n"
                    f"claude 出力末尾:\n{doc_res.output_tail}"
                )
                logger.warning(doc_msg)
                _append_run_failure_log(cfg, doc_msg, attempt=attempt, phase="DOC_SYNC")

        # 6. サブモジュールと親リポジトリのローカルコミット
        commit_res: CommitResult = commit_loopdev_changes(
            cfg,
            task_input=effective_task,
            attempt=attempt,
        )
        # state_dir 側のアクティブ失敗ポインタのみ消し、run_log_dir 内の履歴は残す
        (cfg.state_dir / "last-failure.txt").unlink(missing_ok=True)

        _publish_markdown_artifact(
            key="loopdev-run-result",
            markdown=(
                "## LoopDev Result: SUCCEEDED\n\n"
                f"- **Attempts:** {attempt} / {cfg.max_loops}\n"
                f"- **Branch:** `{commit_res.branch}`\n"
                f"- **Commit:** `{commit_res.commit_sha[:8]}`\n"
                f"- **Checkpoint:** `{commit_res.checkpoint_tag}`\n"
                f"- **Logs:** `{cfg.effective_log_dir}`\n"
            ),
            description="LoopDev succeeded summary",
        )
        return LoopdevRunResult(
            succeeded=True,
            attempts=attempt,
            branch=commit_res.branch,
            commit_sha=commit_res.commit_sha,
            checkpoint_tag=commit_res.checkpoint_tag,
            message=f"LoopDev が完了しました (logs: {cfg.effective_log_dir})",
        )

    final_msg = (
        f"最大試行回数 ({cfg.max_loops} 回) 以内に検証を通過できませんでした。"
        f"環境は直前の正常状態へ切り戻されています (logs: {cfg.effective_log_dir})。"
    )
    logger.error(final_msg)
    _publish_markdown_artifact(
        key="loopdev-run-result",
        markdown=(
            "## LoopDev Result: FAILED (Max Loops Exceeded)\n\n"
            f"- **Attempts:** {cfg.max_loops} / {cfg.max_loops}\n"
            f"- **Branch:** `{branch}`\n"
            f"- **Logs:** `{cfg.effective_log_dir}`\n\n"
            "### Last Failure\n\n"
            f"```text\n{last_failure_context}\n```"
        ),
        description="LoopDev failed summary",
    )
    return LoopdevRunResult(
        succeeded=False,
        attempts=cfg.max_loops,
        branch=branch,
        last_failure=last_failure_context,
        message=final_msg,
    )


@flow(name="aiops-rollback", log_prints=False)
def rollback_flow(
    settings: AiopsSettings | None = None,
    *,
    ref: str | None = None,
) -> str:
    cfg = settings or AiopsSettings.from_env()
    ensure_local_exclude(cfg)
    target = resolve_rollback_target(cfg, ref=ref)
    sha = reset_to_ref(cfg, target)
    trigger_rebuild(cfg, ["backend", "frontend"])
    return sha


@flow(name="aiops-abort", log_prints=False)
def abort_flow(
    settings: AiopsSettings | None = None,
) -> str:
    cfg = settings or AiopsSettings.from_env()
    ensure_local_exclude(cfg)
    orig_branch = abort_to_orig_branch(cfg)
    trigger_rebuild(cfg, ["backend", "frontend"])
    return orig_branch


@flow(name="aiops-diagnose", log_prints=False)
def diagnose_flow(
    skip_direct: bool = False,
    prom_window: str | None = None,
    settings: AiopsSettings | None = None,
) -> DiagnoseReport:
    cfg = settings or AiopsSettings.from_env()
    effective = (
        cfg.model_copy(update={"prom_window": prom_window})
        if prom_window
        else cfg
    )
    out_path = effective.state_dir / "diagnose-latest.txt"
    report = diagnose_task(effective, output_path=out_path)
    _publish_markdown_artifact(
        key="aiops-diagnose-summary",
        markdown=(
            f"## Diagnose Summary (`{report.status}`)\n\n"
            f"```text\n{report.to_summary_text()}\n```"
        ),
        description=f"Observability diagnose at {report.timestamp_utc}",
    )
    return report


@flow(name="aiops-cleanup", log_prints=False)
def cleanup_flow(
    keep_count: int = 5,
    dry_run: bool = True,
    clean_dirs: bool = True,
    clean_branches: bool = True,
    settings: AiopsSettings | None = None,
) -> CleanupSummary:
    cfg = settings or AiopsSettings.from_env()
    summary = run_cleanup(
        cfg,
        keep_override=keep_count,
        dry_run=dry_run,
        clean_dirs=clean_dirs,
        clean_branches=clean_branches,
    )
    _publish_markdown_artifact(
        key="aiops-cleanup-summary",
        markdown=(
            f"## Cleanup Summary (`dry_run={dry_run}`, `keep={keep_count}`)\n\n"
            f"```text\n{summary.to_report_text()}\n```"
        ),
        description="Cleanup execution summary",
    )
    return summary
