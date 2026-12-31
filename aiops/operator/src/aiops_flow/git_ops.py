from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import os

from pydantic import BaseModel, Field

from aiops_flow.config import AiopsSettings
from aiops_flow.models import LoopdevState

FORBIDDEN_APP_FILES: frozenset[str] = frozenset(
    {
        "app/backend/Dockerfile",
        "app/frontend/Dockerfile",
        "app/frontend/nginx.conf",
    }
)
FORBIDDEN_APP_PREFIXES: tuple[str, ...] = ("app/db/",)
ALLOWED_CODE_FIX_PREFIXES: tuple[str, ...] = ("app/backend/", "app/frontend/")


class GitOpsError(RuntimeError):
    """Git 操作の失敗を表す例外。"""


class ChangedTargets(BaseModel):
    backend: bool = False
    frontend: bool = False

    @property
    def any_changed(self) -> bool:
        return self.backend or self.frontend

    def rebuild_targets(self) -> list[str]:
        targets: list[str] = []
        if self.backend:
            targets.append("backend")
        if self.frontend:
            targets.append("frontend")
        return targets


class CommitResult(BaseModel):
    branch: str
    commit_sha: str
    checkpoint_tag: str
    wiki_committed: bool = False


class RepoStatus(BaseModel):
    current_branch: str
    orig_branch: str | None = None
    last_good_sha: str | None = None
    checkpoints: list[str] = Field(default_factory=list)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _run_git(
    repo_dir: Path,
    args: Sequence[str],
    *,
    check: bool = True,
    text: bool = True,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=text,
        check=False,
    )
    if check and proc.returncode != 0:
        stderr = (
            proc.stderr.strip()
            if isinstance(proc.stderr, str)
            else proc.stderr.decode("utf-8", errors="replace").strip()
        )
        raise GitOpsError(
            f"git {' '.join(args)} failed (exit={proc.returncode}): {stderr}"
        )
    return proc


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str]]:
    if not raw:
        return []
    entries: list[tuple[str, str]] = []
    tokens = raw.split(b"\x00")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if not token:
            i += 1
            continue
        status = token[:2].decode("utf-8", errors="replace")
        path = token[3:].decode("utf-8", errors="replace")
        entries.append((status, path))
        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            i += 2
        else:
            i += 1
    return entries


def _remove_path_and_empty_parents(path: Path, stop_at: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)

    parent = path.parent
    resolved_stop = stop_at.resolve()
    while parent.resolve() != resolved_stop:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def has_wiki_submodule(workspace_dir: Path) -> bool:
    return (workspace_dir / "docs" / "wiki" / ".git").exists()


# 互換用
def state_file_path(settings: AiopsSettings) -> Path:
    return settings.state_dir / "state.json"


def _resolve_state_write_target(settings: AiopsSettings, link_path: Path) -> Path:
    if settings.run_log_dir is not None:
        return settings.run_log_dir / "state.json"

    if link_path.is_symlink():
        resolved = link_path.resolve()
        if resolved.parent.is_dir():
            return resolved
        link_path.unlink(missing_ok=True)

    return link_path


def _update_state_symlink(link_path: Path, target_path: Path) -> None:
    resolved_target = target_path.resolve()
    link_abs = link_path.parent.resolve() / link_path.name
    if link_abs == resolved_target:
        return

    link_path.parent.mkdir(parents=True, exist_ok=True)
    rel_target = os.path.relpath(resolved_target, start=link_path.parent.resolve())

    tmp_link = link_path.parent / f".{link_path.name}.tmp.{os.getpid()}"
    tmp_link.unlink(missing_ok=True)
    tmp_link.symlink_to(rel_target)
    os.replace(tmp_link, link_path)


def load_state(settings: AiopsSettings) -> LoopdevState:
    path = state_file_path(settings)
    if not path.is_file():
        return LoopdevState()
    return LoopdevState.model_validate_json(path.read_text(encoding="utf-8"))


def save_state(settings: AiopsSettings, state: LoopdevState) -> Path:
    updated = state.model_copy(
        update={"updated_at_utc": _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")}
    )
    link_path = state_file_path(settings)
    target_path = _resolve_state_write_target(settings, link_path)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(
        updated.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )
    _update_state_symlink(link_path, target_path)
    return target_path


def ensure_local_exclude(settings: AiopsSettings) -> None:
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    git_dir_proc = _run_git(
        settings.workspace_dir,
        ["rev-parse", "--git-path", "info/exclude"],
        check=False,
    )
    if git_dir_proc.returncode != 0:
        return
    exclude_path = Path(git_dir_proc.stdout.strip())
    if not exclude_path.is_absolute():
        exclude_path = settings.workspace_dir / exclude_path
    if not exclude_path.is_file():
        return

    existing = set(exclude_path.read_text(encoding="utf-8").splitlines())
    missing = [item for item in (".loopdev/", "loopdev/", ".env.aiops") if item not in existing]
    if missing:
        with exclude_path.open("a", encoding="utf-8") as fp:
            fp.write("\n" + "\n".join(missing) + "\n")


def current_branch(repo_dir: Path) -> str | None:
    proc = _run_git(repo_dir, ["symbolic-ref", "--short", "-q", "HEAD"], check=False)
    if proc.returncode != 0:
        return None
    name = proc.stdout.strip()
    return name or None


def head_sha(repo_dir: Path, *, short: bool = False) -> str:
    args = ["rev-parse", "--short", "HEAD"] if short else ["rev-parse", "HEAD"]
    return _run_git(repo_dir, args).stdout.strip()


def ensure_clean_worktree(settings: AiopsSettings) -> None:
    ws = settings.workspace_dir

    if has_wiki_submodule(ws):
        wiki_dir = ws / "docs" / "wiki"
        wiki_status = _run_git(wiki_dir, ["status", "--porcelain"]).stdout.strip()
        if wiki_status:
            raise GitOpsError(
                "docs/wiki サブモジュールに未コミットの変更があります。先に整理してください。\n"
                + wiki_status
            )

    parent_status = _run_git(
        ws, ["status", "--porcelain", "--ignore-submodules=none"]
    ).stdout.strip()
    if parent_status:
        raise GitOpsError(
            "親リポジトリに未コミットの変更があります。コミットまたは退避してから実行してください。\n"
            + parent_status
        )


def prepare_branch(
    settings: AiopsSettings,
    *,
    now: datetime | None = None,
) -> tuple[str, LoopdevState]:
    ws = settings.workspace_dir
    ensure_local_exclude(settings)
    state = load_state(settings)
    branch = current_branch(ws)

    if branch is None or not branch.startswith("loopdev/"):
        orig_branch = branch or head_sha(ws)
        orig_wiki_ref: str | None = None
        if has_wiki_submodule(ws):
            wiki_dir = ws / "docs" / "wiki"
            orig_wiki_ref = current_branch(wiki_dir) or head_sha(wiki_dir)

        ts = (now or _utc_now()).astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
        new_branch = f"loopdev/{ts}"
        _run_git(ws, ["checkout", "-b", new_branch])
        _run_git(ws, ["config", f"branch.{new_branch}.pushRemote", "no_push"])

        if has_wiki_submodule(ws):
            wiki_dir = ws / "docs" / "wiki"
            _run_git(wiki_dir, ["checkout", "-B", new_branch])
            _run_git(wiki_dir, ["config", f"branch.{new_branch}.pushRemote", "no_push"])

        branch = new_branch
        state = state.model_copy(
            update={
                "orig_branch": orig_branch,
                "orig_wiki_ref": orig_wiki_ref,
            }
        )

    sha = head_sha(ws)
    _run_git(ws, ["tag", "-f", "loopdev-last-good", "HEAD"])
    state = state.model_copy(update={"last_good_sha": sha})
    save_state(settings, state)
    return branch, state


def _is_allowed_code_fix_path(rel_path: str) -> bool:
    if rel_path in FORBIDDEN_APP_FILES:
        return False
    if rel_path.startswith(FORBIDDEN_APP_PREFIXES):
        return False
    if Path(rel_path).name.lower() == "readme.md":
        return False
    return rel_path.startswith(ALLOWED_CODE_FIX_PREFIXES)


def _is_tracked_in_head(repo_dir: Path, rel_path: str) -> bool:
    proc = _run_git(repo_dir, ["cat-file", "-e", f"HEAD:{rel_path}"], check=False)
    return proc.returncode == 0


def sanitize_code_fix_tree(
    settings: AiopsSettings,
    *,
    attempt: int | None = None,
) -> list[str]:
    """[MODE: CODE_FIX] 後に許可外パスへの変更内容をログへ記録してから復元する。"""
    ws = settings.workspace_dir
    reverted: list[str] = []
    snapshots: list[str] = []

    if has_wiki_submodule(ws):
        wiki_dir = ws / "docs" / "wiki"
        wiki_status = _run_git(wiki_dir, ["status", "--porcelain"]).stdout.strip()
        if wiki_status:
            snapshots.append(f"--- reverted: docs/wiki ---\n{wiki_status}\n")
            _run_git(wiki_dir, ["checkout", "--", "."], check=False)
            _run_git(wiki_dir, ["clean", "-fd"], check=False)
            reverted.append("docs/wiki")

    proc = _run_git(
        ws,
        ["status", "--porcelain=v1", "-z", "-uall", "--ignore-submodules=all"],
        text=False,
    )
    for status, rel_path in _parse_porcelain_z(proc.stdout):
        if _is_allowed_code_fix_path(rel_path):
            continue
        snapshots.append(_capture_revert_preview(ws, status, rel_path))
        if _is_tracked_in_head(ws, rel_path):
            _run_git(ws, ["checkout", "HEAD", "--", rel_path], check=False)
        else:
            if status != "??":
                _run_git(ws, ["rm", "-f", "--cached", "--ignore-unmatch", "--", rel_path], check=False)
            _remove_path_and_empty_parents(ws / rel_path, ws)
        reverted.append(rel_path)

    _write_sanitize_log(settings, "code-fix", snapshots, attempt)
    return reverted


def sanitize_doc_sync_tree(
    settings: AiopsSettings,
    *,
    attempt: int | None = None,
) -> list[str]:
    """[MODE: DOC_SYNC] 後に許可外変更をログへ記録し、ステージング済みコードを保護する。"""
    ws = settings.workspace_dir
    reverted: list[str] = []
    snapshots: list[str] = []

    proc = _run_git(
        ws,
        ["status", "--porcelain=v1", "-z", "-uall", "--ignore-submodules=all"],
        text=False,
    )
    for status, rel_path in _parse_porcelain_z(proc.stdout):
        if rel_path == "README.md" or rel_path == "docs/wiki" or rel_path.startswith("docs/wiki/"):
            continue
        if status == "??":
            snapshots.append(_capture_revert_preview(ws, status, rel_path))
            _remove_path_and_empty_parents(ws / rel_path, ws)
            reverted.append(rel_path)
        elif status[1] != " ":
            snapshots.append(_capture_revert_preview(ws, status, rel_path))
            _run_git(ws, ["checkout", "--", rel_path], check=False)
            reverted.append(rel_path)

    _write_sanitize_log(settings, "doc-sync", snapshots, attempt)
    return reverted


def detect_changed_targets(settings: AiopsSettings) -> ChangedTargets:
    ws = settings.workspace_dir
    be = bool(_run_git(ws, ["status", "--porcelain", "--", "app/backend"]).stdout.strip())
    fe = bool(_run_git(ws, ["status", "--porcelain", "--", "app/frontend"]).stdout.strip())
    return ChangedTargets(backend=be, frontend=fe)


def stage_code_changes(settings: AiopsSettings) -> None:
    ws = settings.workspace_dir
    existing = [p for p in ("app/backend", "app/frontend") if (ws / p).exists()]
    if existing:
        _run_git(ws, ["add", "--", *existing])


def get_staged_diff_stat(settings: AiopsSettings) -> str:
    return _run_git(settings.workspace_dir, ["diff", "--cached", "--stat"]).stdout.strip()


def get_staged_diff_excerpt(settings: AiopsSettings, max_lines: int = 120) -> str:
    diff_text = _run_git(settings.workspace_dir, ["diff", "--cached", "-U2"]).stdout
    lines = diff_text.splitlines()
    return "\n".join(lines[:max_lines])


def commit_loopdev_changes(
    settings: AiopsSettings,
    task_input: str,
    attempt: int,
    *,
    now: datetime | None = None,
) -> CommitResult:
    ws = settings.workspace_dir
    short_task = " ".join(task_input.splitlines()).strip()[:50] or "update"
    ts = (now or _utc_now()).astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    step_tag = f"loopdev-step-{ts}-{attempt}"

    wiki_committed = False
    if has_wiki_submodule(ws):
        wiki_dir = ws / "docs" / "wiki"
        if _run_git(wiki_dir, ["status", "--porcelain"]).stdout.strip():
            _run_git(wiki_dir, ["add", "-A"])
            _run_git(wiki_dir, ["commit", "-m", f"docs(loopdev): {short_task}"])
            _run_git(ws, ["add", "docs/wiki"])
            wiki_committed = True
    elif (ws / "docs" / "wiki").is_dir():
        if _run_git(ws, ["status", "--porcelain", "--", "docs/wiki"]).stdout.strip():
            _run_git(ws, ["add", "docs/wiki"])

    if (ws / "README.md").exists():
        if _run_git(ws, ["status", "--porcelain", "--", "README.md"]).stdout.strip():
            _run_git(ws, ["add", "README.md"])

    _run_git(ws, ["commit", "-m", f"feat(loopdev): {short_task}"])
    sha = head_sha(ws)
    _run_git(ws, ["tag", "-f", step_tag, "HEAD"])
    _run_git(ws, ["tag", "-f", "loopdev-last-good", "HEAD"])

    state = load_state(settings).model_copy(
        update={"last_good_sha": sha, "last_failure": None}
    )
    save_state(settings, state)

    branch = current_branch(ws) or sha
    return CommitResult(
        branch=branch,
        commit_sha=sha,
        checkpoint_tag=step_tag,
        wiki_committed=wiki_committed,
    )


def _capture_revert_preview(ws: Path, status: str, rel_path: str) -> str:
    target = ws / rel_path
    header = f"--- reverted: {rel_path} (git_status='{status}') ---"
    if status == "??":
        if target.is_file():
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()[:40]
            body = "\n".join(lines)
        elif target.is_dir():
            children = [str(p.relative_to(ws)) for p in list(target.rglob("*"))[:30]]
            body = "untracked directory contents:\n" + "\n".join(children)
        else:
            body = "(missing or special file)"
    else:
        diff_out = _run_git(ws, ["diff", "--", rel_path], check=False).stdout
        if not diff_out.strip():
            diff_out = _run_git(ws, ["diff", "HEAD", "--", rel_path], check=False).stdout
        body = "\n".join(diff_out.splitlines()[:40])
    return f"{header}\n{body}\n"


def resolve_rollback_target(settings: AiopsSettings, ref: str | None = None) -> str:
    if ref and ref.strip():
        return ref.strip()

    state = load_state(settings)
    if state.last_good_sha:
        return state.last_good_sha

    tag_check = _run_git(
        settings.workspace_dir,
        ["rev-parse", "-q", "--verify", "refs/tags/loopdev-last-good"],
        check=False,
    )
    if tag_check.returncode == 0:
        return "loopdev-last-good"

    raise GitOpsError(
        "切り戻し先のチェックポイントが見つかりません。タグ名または SHA を指定してください。"
    )


def _state_dir_clean_excludes(settings: AiopsSettings) -> list[str]:
    excludes = [
        "-e", ".loopdev",
        "-e", ".loopdev/",
        "-e", "loopdev",
        "-e", "loopdev/",
        "-e", "app/frontend/node_modules"
    ]
    ws_resolved = settings.workspace_dir.resolve()
    for target in (settings.state_dir, settings.effective_log_dir):
        try:
            rel = target.resolve().relative_to(ws_resolved).as_posix().rstrip("/")
            if rel and rel not in {".loopdev", "loopdev"}:
                excludes.extend(["-e", rel, "-e", f"{rel}/"])
        except ValueError:
            pass
    return excludes


def reset_to_ref(settings: AiopsSettings, target_ref: str) -> str:
    ws = settings.workspace_dir
    branch = current_branch(ws)
    # git reset / clean の前に現在の状態を退避する
    prev_state = load_state(settings)

    _run_git(ws, ["reset", "--hard", target_ref])
    _run_git(ws, ["clean", "-fd", *_state_dir_clean_excludes(settings)])

    if has_wiki_submodule(ws):
        wiki_dir = ws / "docs" / "wiki"
        _run_git(wiki_dir, ["reset", "--hard"], check=False)
        _run_git(wiki_dir, ["clean", "-fd"], check=False)
        _run_git(ws, ["submodule", "update", "--force", "docs/wiki"])
        if branch:
            _run_git(wiki_dir, ["checkout", "-B", branch], check=False)
            _run_git(wiki_dir, ["config", f"branch.{branch}.pushRemote", "no_push"], check=False)

    sha = head_sha(ws)
    updated_state = prev_state.model_copy(update={"last_good_sha": sha})
    save_state(settings, updated_state)
    return sha


def _write_sanitize_log(
    settings: AiopsSettings,
    mode_slug: str,
    snapshots: list[str],
    attempt: int | None,
) -> None:
    if not snapshots:
        return
    log_dir = settings.effective_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"-{attempt}" if attempt is not None else ""
    log_path = log_dir / f"sanitize-{mode_slug}{suffix}.log"
    log_path.write_text("\n".join(snapshots), encoding="utf-8")


def abort_to_orig_branch(settings: AiopsSettings) -> str:
    ws = settings.workspace_dir
    state = load_state(settings)
    if not state.orig_branch:
        raise GitOpsError(
            "state.json に orig_branch が記録されていません。手動でブランチを切り替えてください。"
        )

    orig_branch = state.orig_branch
    _run_git(ws, ["reset", "--hard"])
    _run_git(ws, ["clean", "-fd", *_state_dir_clean_excludes(settings)])
    _run_git(ws, ["checkout", orig_branch])

    if has_wiki_submodule(ws):
        wiki_dir = ws / "docs" / "wiki"
        _run_git(wiki_dir, ["reset", "--hard"], check=False)
        _run_git(wiki_dir, ["clean", "-fd"], check=False)
        if state.orig_wiki_ref:
            res = _run_git(wiki_dir, ["checkout", state.orig_wiki_ref], check=False)
            if res.returncode != 0:
                _run_git(ws, ["submodule", "update", "--force", "docs/wiki"])
        else:
            _run_git(ws, ["submodule", "update", "--force", "docs/wiki"])

    return orig_branch


def get_repo_status(settings: AiopsSettings) -> RepoStatus:
    ws = settings.workspace_dir
    state = load_state(settings)
    branch = current_branch(ws) or head_sha(ws, short=True)
    tags_raw = _run_git(
        ws,
        ["tag", "-l", "loopdev-*", "--sort=-creatordate"],
        check=False,
    ).stdout.splitlines()
    return RepoStatus(
        current_branch=branch,
        orig_branch=state.orig_branch,
        last_good_sha=state.last_good_sha,
        checkpoints=[t for t in tags_raw if t][:10],
    )
