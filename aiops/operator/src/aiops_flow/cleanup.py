from __future__ import annotations

from datetime import datetime, timezone
import fnmatch
from pathlib import Path
import shutil
import subprocess

from pydantic import BaseModel, Field

from aiops_flow.config import AiopsSettings
from aiops_flow.git_ops import has_wiki_submodule, load_state, state_file_path

_PROTECTED_TOP_DIRS: frozenset[str] = frozenset(
    {
        ".claude",
        ".git",
        ".github",
        "aiops",
        "app",
        "deploy",
        "docs",
        "envoy",
        "iac",
        "observability",
        "otel-collector",
        "scripts",
    }
)

PATH_INDEX = 2

class CleanupEntry(BaseModel):
    name: str
    timestamp: str


class DirCleanupResult(BaseModel):
    target_dir: Path
    exists: bool = True
    kept: list[CleanupEntry] = Field(default_factory=list)
    deleted: list[CleanupEntry] = Field(default_factory=list)


class BranchCleanupResult(BaseModel):
    label: str
    repo_dir: Path
    kept: list[CleanupEntry] = Field(default_factory=list)
    deleted: list[CleanupEntry] = Field(default_factory=list)
    skipped_checked_out: list[CleanupEntry] = Field(default_factory=list)
    protected_base: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)


class CleanupSummary(BaseModel):
    dry_run: bool
    directories: DirCleanupResult | None = None
    branches: list[BranchCleanupResult] = Field(default_factory=list)

    def to_report_text(self) -> str:
        lines: list[str] = []
        mode_tag = "DRY-RUN DELETE" if self.dry_run else "DELETED"

        if self.directories is not None:
            d = self.directories
            lines.append(
                f"=== 1. ディレクトリ整理 (target={d.target_dir}, dry_run={self.dry_run}) ==="
            )
            if not d.exists:
                lines.append("対象ディレクトリが存在しないためスキップしました。")
            elif not d.kept and not d.deleted:
                lines.append("直下にサブディレクトリはありません。")
            else:
                total_keep = len(d.kept)
                for idx, item in enumerate(d.kept, start=1):
                    lines.append(f"[KEEP {idx}/{total_keep}] {item.timestamp}  {item.name}")
                for item in d.deleted:
                    lines.append(f"[{mode_tag}] {item.timestamp}  {item.name}")
                lines.append(
                    f"ディレクトリ整理結果: 保持 {len(d.kept)} 件 / 削除 {len(d.deleted)} 件"
                )

        for b in self.branches:
            lines.append(
                f"=== 2. ブランチ整理 [{b.label}] (dry_run={self.dry_run}) ==="
            )
            for base in b.protected_base:
                lines.append(f"[PROTECTED BASE] {base}")
            if not b.kept and not b.deleted and not b.skipped_checked_out:
                lines.append("パターンに一致するローカルブランチはありません。")
                continue
            total_keep = len(b.kept)
            for idx, item in enumerate(b.kept, start=1):
                lines.append(f"[KEEP {idx}/{total_keep}] {item.timestamp}  {item.name}")
            for item in b.skipped_checked_out:
                lines.append(
                    f"[SKIP/CHECKED-OUT] {item.timestamp}  {item.name} (チェックアウト中のため保護)"
                )
            for item in b.deleted:
                lines.append(f"[{mode_tag}] {item.timestamp}  {item.name}")
            for failed in b.failed:
                lines.append(f"[FAILED] {failed}")
            lines.append(
                f"ブランチ整理結果 [{b.label}]: "
                f"保持 {len(b.kept) + len(b.skipped_checked_out)} 件 / 削除 {len(b.deleted)} 件"
            )

        return "\n".join(lines)


def _validate_non_negative(name: str, value: int) -> None:
    if value < 0:
        raise ValueError(f"{name} には 0 以上の整数を指定してください (指定値: {value})")


def _validate_target_dir(workspace_dir: Path, target_dir: Path) -> Path:
    resolved_ws = workspace_dir.resolve()
    resolved_target = target_dir.resolve()

    if resolved_target == resolved_ws:
        raise ValueError(
            f"保護対象のディレクトリは一括削除の対象に指定できません: {resolved_target}"
        )

    try:
        rel = resolved_target.relative_to(resolved_ws)
    except ValueError as exc:
        raise ValueError(
            f"リポジトリ外のディレクトリは指定できません: {resolved_target}"
        ) from exc

    if rel.parts and rel.parts[0] in _PROTECTED_TOP_DIRS:
        raise ValueError(
            f"保護対象のディレクトリは一括削除の対象に指定できません: {resolved_target}"
        )

    return resolved_target


def _format_mtime(mtime_sec: float) -> str:
    return datetime.fromtimestamp(mtime_sec, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _resolve_linked_subdir(
    state_link: Path | None,
    resolved_target: Path,
) -> Path | None:
    if state_link is None or not state_link.is_symlink():
        return None
    try:
        resolved_file = state_link.readlink()
    except ValueError:
        return None
    if len(resolved_file.parts) >= 2:
        return Path( resolved_target / "/".join(resolved_file.parts[:-1]))
    return None


def cleanup_directories(
    workspace_dir: Path,
    target_dir: Path,
    *,
    keep_count: int,
    sort_by: str = "mtime",
    dry_run: bool = False,
    protected_state_file: Path | None = None,
) -> DirCleanupResult:
    _validate_non_negative("keep_dir_count", keep_count)

    if not target_dir.exists():
        return DirCleanupResult(target_dir=target_dir, exists=False)

    resolved_target = _validate_target_dir(workspace_dir, target_dir)
    resolved_ws = workspace_dir.resolve()
    protected_subdir = _resolve_linked_subdir(protected_state_file, resolved_target)

    raw_items: list[tuple[int, str, Path]] = []
    for child in resolved_target.iterdir():
        if child.is_symlink() or not child.is_dir() or child.name.startswith("."):
            continue
        st = child.stat()
        raw_items.append((st.st_mtime_ns, _format_mtime(st.st_mtime), child))

    if sort_by == "name":
        raw_items.sort(key=lambda item: item[PATH_INDEX].name, reverse=True)
    else:
        raw_items.sort(key=lambda item: (item[0], item[PATH_INDEX].name), reverse=True)

    kept_raw = list(raw_items[:keep_count])
    delete_candidates = list(reversed(raw_items[keep_count:]))

    print(f"{kept_raw=}, {delete_candidates=}\n")

    delete_raw: list[tuple[int, str, Path]] = []
    for item in delete_candidates:
        if protected_subdir is not None and item[PATH_INDEX].resolve() == protected_subdir:
            kept_raw.append(item)
            continue
        delete_raw.append(item)

    kept_entries = [
        CleanupEntry(
            name=str(path.relative_to(resolved_ws)),
            timestamp=ts_str,
        )
        for _, ts_str, path in kept_raw
    ]

    deleted_entries: list[CleanupEntry] = []
    for _, ts_str, path in delete_raw:
        if not dry_run:
            shutil.rmtree(path)
        deleted_entries.append(
            CleanupEntry(
                name=str(path.relative_to(resolved_ws)),
                timestamp=ts_str,
            )
        )

    return DirCleanupResult(
        target_dir=resolved_target,
        exists=True,
        kept=kept_entries,
        deleted=deleted_entries,
    )


def _checked_out_branches(repo_dir: Path) -> set[str]:
    branches: set[str] = set()

    wt_proc = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if wt_proc.returncode == 0:
        prefix = "branch refs/heads/"
        for line in wt_proc.stdout.splitlines():
            if line.startswith(prefix):
                branches.add(line[len(prefix) :].strip())

    head_proc = subprocess.run(
        ["git", "symbolic-ref", "--short", "-q", "HEAD"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if head_proc.returncode == 0 and head_proc.stdout.strip():
        branches.add(head_proc.stdout.strip())

    return branches


def cleanup_repo_branches(
    repo_dir: Path,
    *,
    label: str,
    patterns: tuple[str, ...],
    protected_branches: tuple[str, ...],
    keep_count: int,
    orig_branch: str | None = None,
    force_delete: bool = True,
    dry_run: bool = False,
) -> BranchCleanupResult:
    _validate_non_negative("keep_branch_count", keep_count)
    result = BranchCleanupResult(label=label, repo_dir=repo_dir)

    check_git = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if check_git.returncode != 0:
        return result

    protected_set = set(protected_branches)
    if orig_branch:
        protected_set.add(orig_branch)

    checked_out = _checked_out_branches(repo_dir)

    refs_proc = subprocess.run(
        [
            "git",
            "for-each-ref",
            "--sort=-committerdate",
            "--format=%(committerdate:iso-strict)\t%(refname:short)",
            "refs/heads/",
        ],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )

    matched: list[CleanupEntry] = []
    for line in refs_proc.stdout.splitlines():
        if "\t" not in line:
            continue
        cdate, bname = line.split("\t", 1)
        if not any(fnmatch.fnmatch(bname, pat) for pat in patterns):
            continue
        if bname in protected_set:
            result.protected_base.append(bname)
            continue
        matched.append(CleanupEntry(name=bname, timestamp=cdate))

    result.kept = matched[:keep_count]
    candidates = list(reversed(matched[keep_count:]))
    del_flag = "-D" if force_delete else "-d"

    for entry in candidates:
        if entry.name in checked_out:
            result.skipped_checked_out.append(entry)
            continue
        if dry_run:
            result.deleted.append(entry)
            continue
        del_proc = subprocess.run(
            ["git", "branch", del_flag, entry.name],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if del_proc.returncode == 0:
            result.deleted.append(entry)
        else:
            result.failed.append(entry.name)

    return result


def run_cleanup(
    settings: AiopsSettings,
    *,
    keep_override: int | None = None,
    target_dir_override: Path | None = None,
    patterns_override: tuple[str, ...] | None = None,
    dry_run: bool = False,
    clean_dirs: bool = True,
    clean_branches: bool = True,
) -> CleanupSummary:
    keep_dir = settings.keep_dir_count if keep_override is None else keep_override
    keep_branch = settings.keep_branch_count if keep_override is None else keep_override
    target_dir = target_dir_override or settings.cleanup_target_dir
    patterns = patterns_override or settings.branch_patterns

    dir_result: DirCleanupResult | None = None
    if clean_dirs:
        dir_result = cleanup_directories(
            settings.workspace_dir,
            target_dir,
            keep_count=keep_dir,
            sort_by=settings.dir_sort_by,
            dry_run=dry_run,
            protected_state_file=state_file_path(settings),
        )

    branch_results: list[BranchCleanupResult] = []
    if clean_branches:
        state = load_state(settings)
        branch_results.append(
            cleanup_repo_branches(
                settings.workspace_dir,
                label="parent-repo",
                patterns=patterns,
                protected_branches=settings.protected_branches,
                keep_count=keep_branch,
                orig_branch=state.orig_branch,
                force_delete=settings.force_branch_delete,
                dry_run=dry_run,
            )
        )
        if settings.clean_submodule_branches and has_wiki_submodule(settings.workspace_dir):
            branch_results.append(
                cleanup_repo_branches(
                    settings.workspace_dir / "docs" / "wiki",
                    label="docs/wiki",
                    patterns=patterns,
                    protected_branches=settings.protected_branches,
                    keep_count=keep_branch,
                    orig_branch=state.orig_wiki_ref,
                    force_delete=settings.force_branch_delete,
                    dry_run=dry_run,
                )
            )

    return CleanupSummary(
        dry_run=dry_run,
        directories=dir_result,
        branches=branch_results,
    )
