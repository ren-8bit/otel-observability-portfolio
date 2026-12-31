from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Literal

from pydantic import BaseModel

from aiops_flow.config import AiopsSettings

CODE_FIX_ALLOWED_TOOLS = (
    "Read,Grep,Glob,"
    "Edit(app/backend/**),Write(app/backend/**),"
    "Edit(app/frontend/**),Write(app/frontend/**)"
)
DOC_SYNC_ALLOWED_TOOLS = (
    "Read,Grep,Glob,"
    "Edit(README.md),Write(README.md),Edit(docs/wiki/**),Write(docs/wiki/**)"
)
DISALLOWED_TOOLS = "Bash,WebFetch,WebSearch"


class ClaudeRunResult(BaseModel):
    mode: Literal["CODE_FIX", "DOC_SYNC"]
    returncode: int
    timed_out: bool
    log_path: Path
    output_tail: str = ""


class VerifyResult(BaseModel):
    ok: bool
    log_path: Path
    error_tail: str = ""


def build_code_fix_prompt(
    task_input: str,
    diagnose_summary: str,
    last_failure_context: str = "",
) -> str:
    prompt = (
        "[MODE: CODE_FIX]\n"
        "以下の課題と観測サマリーにもとづき、許可されたパス内のソースコード・テストコードのみを最小限の変更で修正してください。\n"
        "※ README.md や docs/wiki/ のドキュメント更新は後続の [MODE: DOC_SYNC] で実施します。"
        "このフェーズでは README.md を作成・編集しないでください。\n\n"
        f"## 課題\n{task_input}\n\n"
        f"## 直近の観測サマリー\n{diagnose_summary}"
    )
    if last_failure_context.strip():
        prompt += (
            "\n\n## 前回ループでの失敗原因（同じ失敗を避けて修正すること）\n"
            f"{last_failure_context}"
        )
    return prompt


def build_doc_sync_prompt(
    task_input: str,
    diff_stat: str,
    diff_excerpt: str,
    workspace_dir: str,
) -> str:
    readme_target = f"{workspace_dir}/README.md" if workspace_dir else "./README.md"
    wiki_target = f"{workspace_dir}/docs/wiki/" if workspace_dir else "./docs/wiki/"
    return (
        "[MODE: DOC_SYNC]\n"
        "検証を通過した以下のコード差分にもとづき、仕様・エンドポイント・挙動に変更がある場合のみ "
        f"リポジトリ直下の `{readme_target}` または `{wiki_target}` 配下の該当ドキュメントを更新してください。\n"
        "※ `app/backend/README.md`・`app/frontend/README.md`・`aiops/README.md` など、"
        "別ディレクトリ配下に `README.md` を作成することは禁止です。\n"
        "記載変更が不要な場合はファイルを編集せず理由のみ答えてください。\n\n"
        f"## 実施した課題\n{task_input}\n\n"
        f"## 変更ファイル一覧\n{diff_stat}\n\n"
        f"## コード差分（抜粋）\n{diff_excerpt}"
    )


def run_claude(
    settings: AiopsSettings,
    *,
    mode: Literal["CODE_FIX", "DOC_SYNC"],
    prompt: str,
    attempt: int,
) -> ClaudeRunResult:
    allowed_tools = (
        CODE_FIX_ALLOWED_TOOLS if mode == "CODE_FIX" else DOC_SYNC_ALLOWED_TOOLS
    )
    cmd = [
        settings.claude_bin,
        "-p",
        prompt,
        "--model",
        settings.active_model,
        "--allowedTools",
        allowed_tools,
        "--disallowedTools",
        DISALLOWED_TOOLS,
    ]

    log_dir = settings.effective_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    slug = mode.lower().replace("_", "-")
    log_path = log_dir / f"claude-{slug}-{attempt}.log"

    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=settings.workspace_dir,
            capture_output=True,
            text=True,
            timeout=settings.claude_timeout_sec,
            check=False,
        )
        returncode = proc.returncode
        combined = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        combined = f"{out}{err}\n[claude_runner] timeout after {settings.claude_timeout_sec}s\n"

    log_path.write_text(combined, encoding="utf-8")
    tail = "\n".join(combined.splitlines()[-25:])

    return ClaudeRunResult(
        mode=mode,
        returncode=returncode,
        timed_out=timed_out,
        log_path=log_path,
        output_tail=tail,
    )


def run_unit_verification(
    settings: AiopsSettings,
    *,
    check_backend: bool,
    check_frontend: bool,
    attempt: int | None = None,
) -> VerifyResult:
    log_dir = settings.effective_log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    verify_log = (
        log_dir / f"verify-{attempt}.log"
        if attempt is not None
        else log_dir / "last-verify.log"
    )
    chunks: list[str] = []

    if check_backend:
        backend_dir = settings.workspace_dir / "app" / "backend"
        proc = subprocess.run(
            ["go", "test", "./..."],
            cwd=backend_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        chunks.append(f"=== go test ./... (exit={proc.returncode}) ===\n{proc.stdout}{proc.stderr}")
        if proc.returncode != 0:
            full_log = "\n".join(chunks)
            verify_log.write_text(full_log, encoding="utf-8")
            return VerifyResult(
                ok=False,
                log_path=verify_log,
                error_tail="\n".join(full_log.splitlines()[-35:]),
            )

    if check_frontend:
        frontend_dir = settings.workspace_dir / "app" / "frontend"
        if not (frontend_dir / "node_modules").is_dir():
            inst = subprocess.run(
                ["npm", "install", "--no-audit", "--no-fund"],
                cwd=frontend_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            chunks.append(
                f"=== npm install (exit={inst.returncode}) ===\n{inst.stdout}{inst.stderr}"
            )
            if inst.returncode != 0:
                full_log = "\n".join(chunks)
                verify_log.write_text(full_log, encoding="utf-8")
                return VerifyResult(
                    ok=False,
                    log_path=verify_log,
                    error_tail="\n".join(full_log.splitlines()[-35:]),
                )

        build = subprocess.run(
            ["npm", "run", "build"],
            cwd=frontend_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        chunks.append(f"=== npm run build (exit={build.returncode}) ===\n{build.stdout}{build.stderr}")
        if build.returncode != 0:
            full_log = "\n".join(chunks)
            verify_log.write_text(full_log, encoding="utf-8")
            return VerifyResult(
                ok=False,
                log_path=verify_log,
                error_tail="\n".join(full_log.splitlines()[-35:]),
            )

    verify_log.write_text("\n".join(chunks), encoding="utf-8")
    return VerifyResult(ok=True, log_path=verify_log)
