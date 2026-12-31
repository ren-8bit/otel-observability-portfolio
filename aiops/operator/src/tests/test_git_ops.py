from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import subprocess

import pytest

from aiops_flow.config import AiopsSettings
from aiops_flow.git_ops import (
    GitOpsError,
    abort_to_orig_branch,
    commit_loopdev_changes,
    current_branch,
    detect_changed_targets,
    ensure_clean_worktree,
    head_sha,
    load_state,
    prepare_branch,
    reset_to_ref,
    sanitize_code_fix_tree,
    sanitize_doc_sync_tree,
    stage_code_changes,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_sample_repo(tmp_path: Path, *, with_submodule: bool = True) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _git(ws, "init", "-b", "main")
    _git(ws, "config", "user.name", "Test Bot")
    _git(ws, "config", "user.email", "test@localhost")

    files = {
        "README.md": "# Portfolio\n",
        "envoy/envoy.yaml": "static_resources: {}\n",
        "app/backend/main.go": "package main\nfunc main() {}\n",
        "app/backend/Dockerfile": "FROM golang:1.24\n",
        "app/frontend/src/App.tsx": "export const App = () => null;\n",
        "app/frontend/nginx.conf": "server {}\n",
        "app/db/init.sql": "SELECT 1;\n",
    }
    for rel, content in files.items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    _git(ws, "add", "-A")
    _git(ws, "commit", "-m", "initial commit")

    if with_submodule:
        wiki_src = tmp_path / "wiki-origin"
        wiki_src.mkdir()
        _git(wiki_src, "init", "-b", "main")
        _git(wiki_src, "config", "user.name", "Test Bot")
        _git(wiki_src, "config", "user.email", "test@localhost")
        (wiki_src / "Home.md").write_text("# Wiki Home\n", encoding="utf-8")
        _git(wiki_src, "add", "-A")
        _git(wiki_src, "commit", "-m", "init wiki")

        _git(ws, "-c", "protocol.file.allow=always", "submodule", "add", str(wiki_src), "docs/wiki")
        _git(ws / "docs" / "wiki", "config", "user.name", "Test Bot")
        _git(ws / "docs" / "wiki", "config", "user.email", "test@localhost")
        _git(ws, "commit", "-m", "add wiki submodule")

    return ws


def test_ensure_clean_worktree_rejects_dirty_parent_and_submodule(tmp_path: Path) -> None:
    ws = _create_sample_repo(tmp_path)
    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})

    ensure_clean_worktree(cfg)

    (ws / "README.md").write_text("# Dirty\n", encoding="utf-8")
    with pytest.raises(GitOpsError, match="親リポジトリに未コミット"):
        ensure_clean_worktree(cfg)
    _git(ws, "checkout", "--", "README.md")

    (ws / "docs" / "wiki" / "Home.md").write_text("# Dirty Wiki\n", encoding="utf-8")
    with pytest.raises(GitOpsError, match="docs/wiki サブモジュールに未コミット"):
        ensure_clean_worktree(cfg)


def test_prepare_branch_creates_no_push_branch_and_state(tmp_path: Path) -> None:
    ws = _create_sample_repo(tmp_path)
    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})

    fixed_now = datetime(2026, 12, 31, 12, 0, 0, tzinfo=timezone.utc)
    branch, state = prepare_branch(cfg, now=fixed_now)

    assert branch == "loopdev/20261231-120000"
    assert current_branch(ws) == branch
    assert current_branch(ws / "docs" / "wiki") == branch
    assert _git(ws, "config", f"branch.{branch}.pushRemote") == "no_push"
    assert _git(ws / "docs" / "wiki", "config", f"branch.{branch}.pushRemote") == "no_push"
    assert state.orig_branch == "main"
    assert state.last_good_sha == head_sha(ws)
    assert "loopdev-last-good" in _git(ws, "tag", "-l")

    # すでに loopdev/* 上にいる場合はブランチを作り直さない
    branch_again, _ = prepare_branch(cfg, now=datetime(2026, 12, 31, 13, 0, 0, tzinfo=timezone.utc))
    assert branch_again == branch


def test_sanitize_code_fix_tree_reverts_forbidden_paths_and_keeps_app_code(tmp_path: Path) -> None:
    ws = _create_sample_repo(tmp_path)
    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    prepare_branch(cfg)

    # 許可パスへの変更
    (ws / "app" / "backend" / "main.go").write_text("package main\n// updated\n", encoding="utf-8")
    # 禁止パスへの変更・新規ファイル作成
    (ws / "envoy" / "envoy.yaml").write_text("hacked: true\n", encoding="utf-8")
    (ws / "app" / "backend" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (ws / "app" / "db" / "init.sql").write_text("DROP TABLE x;\n", encoding="utf-8")
    (ws / "README.md").write_text("# Premature doc edit\n", encoding="utf-8")
    (ws / "evil_dir").mkdir()
    (ws / "evil_dir" / "secret.txt").write_text("nope\n", encoding="utf-8")
    (ws / "docs" / "wiki" / "Home.md").write_text("# Premature wiki edit\n", encoding="utf-8")

    reverted = sanitize_code_fix_tree(cfg)

    assert "docs/wiki" in reverted
    assert "envoy/envoy.yaml" in reverted
    assert "app/backend/Dockerfile" in reverted
    assert "app/db/init.sql" in reverted
    assert "README.md" in reverted
    assert not (ws / "evil_dir").exists()
    assert (ws / "envoy" / "envoy.yaml").read_text(encoding="utf-8") == "static_resources: {}\n"
    assert "// updated" in (ws / "app" / "backend" / "main.go").read_text(encoding="utf-8")

    targets = detect_changed_targets(cfg)
    assert targets.backend is True
    assert targets.frontend is False


def test_sanitize_doc_sync_preserves_staged_code_and_allows_docs(tmp_path: Path) -> None:
    ws = _create_sample_repo(tmp_path)
    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    prepare_branch(cfg)

    main_go = ws / "app" / "backend" / "main.go"
    main_go.write_text("package main\n// verified\n", encoding="utf-8")
    stage_code_changes(cfg)

    # DOC_SYNC 中にコード改変・許可外ファイル作成・ドキュメント更新が混在した状況を再現
    main_go.write_text("package main\n// corrupted during doc sync\n", encoding="utf-8")
    (ws / "app" / "backend" / "untracked.go").write_text("package main\n", encoding="utf-8")
    (ws / "envoy" / "envoy.yaml").write_text("corrupted\n", encoding="utf-8")
    (ws / "README.md").write_text("# Portfolio Updated\n", encoding="utf-8")
    (ws / "docs" / "wiki" / "Home.md").write_text("# Wiki Updated\n", encoding="utf-8")

    sanitize_doc_sync_tree(cfg)

    assert main_go.read_text(encoding="utf-8") == "package main\n// verified\n"
    assert not (ws / "app" / "backend" / "untracked.go").exists()
    assert (ws / "envoy" / "envoy.yaml").read_text(encoding="utf-8") == "static_resources: {}\n"
    assert (ws / "README.md").read_text(encoding="utf-8") == "# Portfolio Updated\n"
    assert (ws / "docs" / "wiki" / "Home.md").read_text(encoding="utf-8") == "# Wiki Updated\n"


def test_commit_reset_and_abort_workflow(tmp_path: Path) -> None:
    ws = _create_sample_repo(tmp_path)
    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    initial_sha = head_sha(ws)
    prepare_branch(cfg)

    (ws / "app" / "backend" / "main.go").write_text("package main\n// v2\n", encoding="utf-8")
    stage_code_changes(cfg)
    (ws / "README.md").write_text("# Portfolio v2\n", encoding="utf-8")
    (ws / "docs" / "wiki" / "Home.md").write_text("# Wiki v2\n", encoding="utf-8")

    result = commit_loopdev_changes(
        cfg,
        task_input="health endpoint update",
        attempt=1,
        now=datetime(2026, 12, 31, 12, 30, 0, tzinfo=timezone.utc),
    )

    assert result.wiki_committed is True
    assert result.checkpoint_tag == "loopdev-step-20261231-123000-1"
    assert load_state(cfg).last_good_sha == result.commit_sha

    # 切り戻しで初期状態へ戻せること
    rolled_sha = reset_to_ref(cfg, initial_sha)
    assert rolled_sha == initial_sha
    assert (ws / "app" / "backend" / "main.go").read_text(encoding="utf-8") == "package main\nfunc main() {}\n"
    assert (ws / "docs" / "wiki" / "Home.md").read_text(encoding="utf-8") == "# Wiki Home\n"

    # --abort で開始前ブランチへ戻せること
    restored_branch = abort_to_orig_branch(cfg)
    assert restored_branch == "main"
    assert current_branch(ws) == "main"
    assert current_branch(ws / "docs" / "wiki") == "main"


def test_save_state_writes_to_run_log_dir_and_creates_relative_symlink(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "workspace"
    run_dir = ws / "loopdev" / "20270101120000"
    cfg_with_run = AiopsSettings.from_env(
        {
            "WORKSPACE_DIR": str(ws),
            "AIOPS_RUN_LOG_DIR": str(run_dir),
        }
    )

    from aiops_flow.git_ops import save_state, state_file_path
    from aiops_flow.models import LoopdevState

    written = save_state(cfg_with_run, LoopdevState(orig_branch="main", last_good_sha="abc1234"))
    link_path = state_file_path(cfg_with_run)

    assert written == run_dir / "state.json"
    assert written.is_file()
    assert link_path.is_symlink()
    assert not link_path.readlink().is_absolute()
    assert link_path.resolve() == written.resolve()

    # run_log_dir 未指定（status / rollback 相当）でもシンボリックリンク経由で読み書きできること
    cfg_without_run = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    loaded = load_state(cfg_without_run)
    assert loaded.orig_branch == "main"

    updated_path = save_state(cfg_without_run, loaded.model_copy(update={"last_good_sha": "def5678"}))
    assert updated_path == written.resolve()
    assert link_path.is_symlink()
    assert load_state(cfg_without_run).last_good_sha == "def5678"
