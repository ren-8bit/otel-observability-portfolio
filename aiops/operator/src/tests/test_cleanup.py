from __future__ import annotations

import os
from pathlib import Path
import subprocess

import pytest

from aiops_flow.cleanup import cleanup_directories, cleanup_repo_branches
from aiops_flow.config import AiopsSettings
from aiops_flow.git_ops import save_state
from aiops_flow.main import main
from aiops_flow.models import LoopdevState


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=merged_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def test_cleanup_directories_keeps_newest_and_deletes_oldest_first(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    loop_dir = ws / "loopdev"
    loop_dir.mkdir(parents=True)

    # 直下の状態ファイルや隠しディレクトリは削除対象外
    (loop_dir / "state.json").write_text("{}\n", encoding="utf-8")
    (loop_dir / ".hidden").mkdir()

    base_ts = 1_700_000_000
    for idx, name in enumerate(["run-1", "run-2", "run-3", "run-4"]):
        d = loop_dir / name
        d.mkdir()
        (d / "log.txt").write_text(name, encoding="utf-8")
        ts = base_ts + idx * 60
        os.utime(d, (ts, ts))

    # dry-run では削除されないこと
    dry_res = cleanup_directories(ws, loop_dir, keep_count=2, dry_run=True)
    assert [e.name for e in dry_res.kept] == ["loopdev/run-4", "loopdev/run-3"]
    assert [e.name for e in dry_res.deleted] == ["loopdev/run-1", "loopdev/run-2"]
    assert (loop_dir / "run-1").is_dir()

    # 本実行で古い順に削除され、直下ファイルと隠しディレクトリが残ること
    res = cleanup_directories(ws, loop_dir, keep_count=2, dry_run=False)
    assert [e.name for e in res.deleted] == ["loopdev/run-1", "loopdev/run-2"]
    assert not (loop_dir / "run-1").exists()
    assert not (loop_dir / "run-2").exists()
    assert (loop_dir / "run-3").is_dir()
    assert (loop_dir / "run-4").is_dir()
    assert (loop_dir / "state.json").is_file()
    assert (loop_dir / ".hidden").is_dir()


def test_cleanup_directories_rejects_protected_or_outside_paths(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    (ws / "app").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ValueError, match="保護対象のディレクトリ"):
        cleanup_directories(ws, ws, keep_count=1)
    with pytest.raises(ValueError, match="保護対象のディレクトリ"):
        cleanup_directories(ws, ws / "app", keep_count=1)
    with pytest.raises(ValueError, match="リポジトリ外"):
        cleanup_directories(ws, outside, keep_count=1)


def test_cleanup_repo_branches_respects_keep_count_and_protections(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _git(ws, "init", "-b", "main")
    _git(ws, "config", "user.name", "Test Bot")
    _git(ws, "config", "user.email", "test@localhost")
    (ws / "README.md").write_text("init\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(
        ws,
        "commit",
        "-m",
        "init",
        env={"GIT_AUTHOR_DATE": "2026-12-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-12-01T00:00:00Z"},
    )

    # パターン外のブランチ（保護される）
    _git(ws, "checkout", "-b", "feature/keep-me")
    _git(ws, "checkout", "main")

    # 異なるコミット日時で対象ブランチを 5 本作成する
    branches_with_dates = [
        ("loopdev/old-checked-out", "2026-12-02T00:00:00Z"),
        ("loopdev/orig-protected", "2026-12-03T00:00:00Z"),
        ("aiops/delete-me-1", "2026-12-04T00:00:00Z"),
        ("loopdev/keep-2", "2026-12-05T00:00:00Z"),
        ("loopdev/keep-1", "2026-12-06T00:00:00Z"),
    ]
    for bname, iso_date in branches_with_dates:
        _git(ws, "checkout", "-b", bname, "main")
        (ws / "README.md").write_text(f"{bname}\n", encoding="utf-8")
        _git(ws, "add", "README.md")
        _git(
            ws,
            "commit",
            "-m",
            bname,
            env={"GIT_AUTHOR_DATE": iso_date, "GIT_COMMITTER_DATE": iso_date},
        )

    # 最も古いブランチをチェックアウト状態にする
    _git(ws, "checkout", "loopdev/old-checked-out")

    res = cleanup_repo_branches(
        ws,
        label="parent-repo",
        patterns=("loopdev/*", "aiops/*"),
        protected_branches=("main", "master"),
        keep_count=2,
        orig_branch="loopdev/orig-protected",
        force_delete=True,
        dry_run=False,
    )

    assert [e.name for e in res.kept] == ["loopdev/keep-1", "loopdev/keep-2"]
    assert res.protected_base == ["loopdev/orig-protected"]
    assert [e.name for e in res.skipped_checked_out] == ["loopdev/old-checked-out"]
    assert [e.name for e in res.deleted] == ["aiops/delete-me-1"]

    remaining = set(_git(ws, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines())
    assert "aiops/delete-me-1" not in remaining
    assert {
        "main",
        "feature/keep-me",
        "loopdev/old-checked-out",
        "loopdev/orig-protected",
        "loopdev/keep-1",
        "loopdev/keep-2",
    }.issubset(remaining)


def test_cli_cleanup_dry_run_reads_state_orig_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _git(ws, "init", "-b", "main")
    _git(ws, "config", "user.name", "Test Bot")
    _git(ws, "config", "user.email", "test@localhost")
    (ws / "a.txt").write_text("a\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-m", "init")
    _git(ws, "branch", "loopdev/a")
    _git(ws, "branch", "loopdev/b")

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(ws)})
    save_state(cfg, LoopdevState(orig_branch="loopdev/a"))

    monkeypatch.setenv("WORKSPACE_DIR", str(ws))
    code = main(["cleanup", "-k", "0", "--branches-only", "--dry-run"])

    assert code == 0
    remaining = set(_git(ws, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines())
    assert {"main", "loopdev/a", "loopdev/b"}.issubset(remaining)


def test_cleanup_directories_protects_active_state_symlink_target(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    loop_dir = ws / "loopdev"
    run_old = loop_dir / "20270101010000"
    run_new = loop_dir / "20270101020000"
    run_old.mkdir(parents=True)
    run_new.mkdir(parents=True)
    os.utime(run_old, (1_700_000_000, 1_700_000_000))
    os.utime(run_new, (1_700_000_600, 1_700_000_600))

    state_real = run_old / "state.json"
    state_real.write_text('{"orig_branch": "main"}\n', encoding="utf-8")
    state_real = run_new / "state.json"
    state_real.write_text('{"orig_branch": "main"}\n', encoding="utf-8")

    state_link = ws / "loopdev" / "state.json"
    state_link.symlink_to("20270101010000/state.json")

    res = cleanup_directories(
        ws,
        loop_dir,
        keep_count=1,
        dry_run=False,
        protected_state_file=state_link,
    )

    assert run_old.is_dir()
    assert state_link.is_file()
    assert res.deleted == []
