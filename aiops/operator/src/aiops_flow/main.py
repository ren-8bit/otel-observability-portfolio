from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys

from aiops_flow.config import AiopsSettings
from aiops_flow.cleanup import run_cleanup
from aiops_flow.deployments import serve_deployments
from aiops_flow.diagnose import run_diagnose
from aiops_flow.flows import (
    abort_flow,
    check_toolchains_task,
    environment_check_flow,
    loopdev_flow,
    rollback_flow,
)
from aiops_flow.sec_report import generate_sec_reports
from aiops_flow.git_ops import GitOpsError, get_repo_status
from aiops_flow.rebuilder import RebuilderError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aiops",
        description="AIOps diagnosis, cleanup, security report, and LoopDev CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. 環境・疎通確認
    p_check = sub.add_parser("check", help="ツールチェーンと内部エンドポイントの疎通を確認する")
    p_check.add_argument("--skip-network", action="store_true", help="HTTP 疎通確認を省略する")

    # 2. 観測データ要約
    p_diag = sub.add_parser("diagnose", help="Prometheus / Loki / Tempo の観測サマリーを生成する")
    p_diag.add_argument("--strict", action="store_true", help="DEGRADED 判定時に終了コード 1 を返す")
    p_diag.add_argument("--skip-direct", action="store_true", help="コンテナ直結プローブを省略する")
    p_diag.add_argument("--window", type=str, default=None, help="Prometheus の集計窓を上書きする (例: 2m)")
    p_diag.add_argument("--output", type=Path, default=None, help="サマリーの出力先ファイルパス")

    # 3. Trivy JSON 変換
    p_sec = sub.add_parser("sec-report", help="Trivy JSON から中間 CSV と Markdown テーブルを生成する")
    p_sec.add_argument("--input", type=Path, required=True, help="Trivy JSON レポートのパス")
    p_sec.add_argument("--csv", type=Path, required=True, help="出力先 CSV パス")
    p_sec.add_argument("--markdown", type=Path, required=True, help="出力先 Markdown パス")

    # 4. ディレクトリ・ブランチ整理 (ステップ 2 後半で接続)
    p_clean = sub.add_parser("cleanup", help="古いディレクトリと作業ブランチを保持数に合わせて削除する")
    p_clean.add_argument("-k", "--keep", type=int, default=None, help="保持する新着ストック数")
    p_clean.add_argument("-d", "--dir", type=Path, default=None, help="整理対象の親ディレクトリ")
    p_clean.add_argument("-p", "--patterns", type=str, default=None, help="対象ブランチのグロブパターン")
    p_clean.add_argument("-n", "--dry-run", action="store_true", help="削除せず対象一覧のみ表示する")
    scope = p_clean.add_mutually_exclusive_group()
    scope.add_argument("--dirs-only", action="store_true", help="ディレクトリ整理のみ実行する")
    scope.add_argument("--branches-only", action="store_true", help="ブランチ整理のみ実行する")

    # 5. LoopDev 実行・状態操作
    p_loop = sub.add_parser("loopdev", help="課題を起点に LoopDev 反復フローを実行する")
    mode = p_loop.add_mutually_exclusive_group(required=True)
    mode.add_argument("--task", type=str, help="実行する課題の内容")
    mode.add_argument("--auto", action="store_true", help="監視異常検知時のみ自動修復を実行する")

    sub.add_parser("status", help="現在の作業ブランチ・チェックポイント・診断状態を表示する")
    sub.add_parser("abort", help="開始前の元ブランチへ戻しコンテナを復旧する")

    p_rb = sub.add_parser("rollback", help="指定チェックポイントへ切り戻しコンテナを復旧する")
    p_rb.add_argument("ref", nargs="?", default=None, help="切り戻し先のタグまたは SHA")

    p_serve = sub.add_parser(
        "serve",
        help="Prefect UI からの手動・定期実行向けに Deployment を登録して待機する",
    )
    p_serve.add_argument(
        "--limit",
        type=int,
        default=1,
        help="同時実行フロー数の上限（Git 競合防止のため既定値 1）",
    )

    return parser


def _run_check(settings: AiopsSettings, skip_network: bool) -> int:
    if skip_network:
        result = {
            "toolchains": check_toolchains_task.fn(settings.claude_bin),
            "endpoints": {},
        }
    else:
        result = environment_check_flow(settings=settings, skip_network=False)

    print("--- Toolchains ---")
    failed = False
    for name, version in result["toolchains"].items():
        print(f"{name:<12} {version}")
        if version == "MISSING":
            failed = True

    if not skip_network:
        print("--- Internal Endpoints ---")
        for name, code in result["endpoints"].items():
            print(f"{name:<12} status={code}")
            if not code.startswith(("2", "3")):
                failed = True

    return 1 if failed else 0


def _run_diagnose(
    settings: AiopsSettings,
    strict: bool,
    skip_direct: bool,
    window: str | None,
    output: Path | None,
) -> int:
    effective = settings.model_copy(update={"prom_window": window}) if window else settings
    report = run_diagnose(effective, skip_direct=skip_direct, output_path=output)
    print(report.to_summary_text())

    if strict and report.status == "DEGRADED":
        return 1
    return 0


def _run_sec_report(input_path: Path, csv_path: Path, markdown_path: Path) -> int:
    if not input_path.is_file():
        print(f"[aiops ERROR] Trivy JSON が見つかりません: {input_path}", file=sys.stderr)
        return 1

    summary = generate_sec_reports(
        input_path=input_path,
        csv_path=csv_path,
        markdown_path=markdown_path,
    )
    print(
        f"[aiops] sec-report generated: total={summary.total_count}, "
        f"high_or_critical={summary.high_or_critical_count}"
    )
    print(f"  csv:      {summary.csv_path}")
    print(f"  markdown: {summary.markdown_path}")
    return 0

def _run_cleanup(
    settings: AiopsSettings,
    keep: int | None,
    target_dir: Path | None,
    patterns_raw: str | None,
    dry_run: bool,
    dirs_only: bool,
    branches_only: bool,
) -> int:
    patterns = (
        tuple(part for part in patterns_raw.split() if part)
        if patterns_raw
        else None
    )
    try:
        summary = run_cleanup(
            settings,
            keep_override=keep,
            target_dir_override=target_dir,
            patterns_override=patterns,
            dry_run=dry_run,
            clean_dirs=not branches_only,
            clean_branches=not dirs_only,
        )
    except ValueError as exc:
        print(f"[aiops ERROR] {exc}", file=sys.stderr)
        return 2

    print(summary.to_report_text())
    has_branch_failure = any(bool(item.failed) for item in summary.branches)
    return 1 if has_branch_failure else 0

def _run_loopdev(settings: AiopsSettings, task: str | None, auto: bool) -> int:
    try:
        result = loopdev_flow(settings=settings, task_input=task, auto=auto)
    except (GitOpsError, ValueError) as exc:
        print(f"[aiops ERROR] {exc}", file=sys.stderr)
        return 1

    if result.skipped:
        print(f"[aiops] {result.message}")
        return 0

    if result.succeeded:
        print("=== LoopDev 完了 ===")
        print(f"branch:     {result.branch}")
        print(f"commit:     {(result.commit_sha or '')[:8]}")
        print(f"checkpoint: {result.checkpoint_tag}")
        return 0

    print(f"[aiops ERROR] {result.message}", file=sys.stderr)
    print(f"最後の失敗理由: {settings.state_dir / 'last-failure.txt'}", file=sys.stderr)
    return 1


def _run_status(settings: AiopsSettings) -> int:
    status = get_repo_status(settings)
    print("=== LOOPDEV STATUS ===")
    print(f"current_branch: {status.current_branch}")
    print(f"orig_branch:    {status.orig_branch or 'none'}")
    print(f"last_good_sha:  {status.last_good_sha or 'none'}")
    print("checkpoints:")
    for tag in status.checkpoints:
        print(f"  - {tag}")
    return 0


def _run_rollback(settings: AiopsSettings, ref: str | None) -> int:
    try:
        sha = rollback_flow(settings=settings, ref=ref)
    except (GitOpsError, RebuilderError) as exc:
        print(f"[aiops ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"[aiops] 切り戻しとコンテナ復旧が完了しました (HEAD={sha[:8]})")
    return 0


def _run_abort(settings: AiopsSettings) -> int:
    try:
        orig_branch = abort_flow(settings=settings)
    except (GitOpsError, RebuilderError) as exc:
        print(f"[aiops ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"[aiops] 元ブランチ ({orig_branch}) への復旧が完了しました。")
    return 0

def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = AiopsSettings.from_env()

    if args.command == "check":
        return _run_check(settings=settings, skip_network=args.skip_network)
    if args.command == "diagnose":
        return _run_diagnose(
            settings=settings,
            strict=args.strict,
            skip_direct=args.skip_direct,
            window=args.window,
            output=args.output,
        )
    if args.command == "sec-report":
        return _run_sec_report(
            input_path=args.input,
            csv_path=args.csv,
            markdown_path=args.markdown,
        )
    if args.command == "cleanup":
        return _run_cleanup(
            settings=settings,
            keep=args.keep,
            target_dir=args.dir,
            patterns_raw=args.patterns,
            dry_run=args.dry_run,
            dirs_only=args.dirs_only,
            branches_only=args.branches_only,
        )
    if args.command == "loopdev":
        return _run_loopdev(settings=settings, task=args.task, auto=args.auto)
    if args.command == "status":
        return _run_status(settings=settings)
    if args.command == "rollback":
        return _run_rollback(settings=settings, ref=args.ref)
    if args.command == "abort":
        return _run_abort(settings=settings)
    if args.command == "serve":
        serve_deployments(limit=args.limit, pause_on_shutdown=True)
        return 0
    
    return 2


if __name__ == "__main__":
    raise SystemExit(main())