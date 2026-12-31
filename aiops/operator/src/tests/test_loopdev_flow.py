from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import httpx
import pytest
import respx

from aiops_flow.config import AiopsSettings
from aiops_flow.flows import abort_flow, loopdev_flow, rollback_flow
from aiops_flow.git_ops import GitOpsError, current_branch, head_sha, load_state


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _create_test_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _git(ws, "init", "-b", "main")
    _git(ws, "config", "user.name", "LoopDev Test")
    _git(ws, "config", "user.email", "test@localhost")

    files = {
        "README.md": "# Portfolio\n",
        "envoy/envoy.yaml": "static_resources: {}\n",
        "app/backend/go.mod": "module example.com/testbackend\n\ngo 1.22\n",
        "app/backend/main.go": "package main\n\nfunc Health() string { return \"ok\" }\nfunc main() {}\n",
        "app/backend/main_test.go": (
            "package main\n\nimport \"testing\"\n\n"
            "func TestHealth(t *testing.T) {\n"
            "\tif Health() != \"ok\" {\n"
            "\t\tt.Fatalf(\"unexpected health: %s\", Health())\n"
            "\t}\n"
            "}\n"
        ),
        "app/backend/Dockerfile": "FROM golang:1.24\n",
        "app/frontend/package.json": json.dumps(
            {"name": "test-fe", "version": "1.0.0", "scripts": {"build": "node build.mjs"}},
            indent=2,
        )
        + "\n",
        "app/frontend/build.mjs": "process.exit(0);\n",
        "app/frontend/src/App.tsx": "export const App = () => 'v1';\n",
        "app/frontend/nginx.conf": "server {}\n",
        "app/db/init.sql": "SELECT 1;\n",
    }
    for rel, content in files.items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    # テストで npm install が外部ネットワークへ出ないよう node_modules を配置（git clean でも除外される）
    nm_keep = ws / "app" / "frontend" / "node_modules" / ".keep"
    nm_keep.parent.mkdir(parents=True, exist_ok=True)
    nm_keep.write_text("", encoding="utf-8")
    (ws / ".gitignore").write_text("app/frontend/node_modules/\nloopdev/\n", encoding="utf-8")

    _git(ws, "add", "-A")
    _git(ws, "commit", "-m", "initial commit")

    # docs/wiki サブモジュールを作成する
    wiki_origin = tmp_path / "wiki-origin"
    wiki_origin.mkdir()
    _git(wiki_origin, "init", "-b", "main")
    _git(wiki_origin, "config", "user.name", "LoopDev Test")
    _git(wiki_origin, "config", "user.email", "test@localhost")
    (wiki_origin / "Home.md").write_text("# Wiki v1\n", encoding="utf-8")
    _git(wiki_origin, "add", "-A")
    _git(wiki_origin, "commit", "-m", "init wiki")

    _git(
        ws,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(wiki_origin),
        "docs/wiki",
    )
    _git(ws / "docs" / "wiki", "config", "user.name", "LoopDev Test")
    _git(ws / "docs" / "wiki", "config", "user.email", "test@localhost")
    _git(ws, "commit", "-m", "add wiki submodule")
    return ws


def _create_claude_stub(tmp_path: Path, body_code: str) -> tuple[Path, Path]:
    """シナリオ駆動の claude スタブを作成し、(実行パス, 呼び出しログJSONパス) を返す。"""
    calls_file = tmp_path / "claude_calls.json"
    stub_path = tmp_path / "fake-claude"
    script = f"""#!{sys.executable}
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
prompt = ""
if "-p" in args:
    idx = args.index("-p")
    if idx + 1 < len(args):
        prompt = args[idx + 1]

mode = "DOC_SYNC" if prompt.lstrip().startswith("[MODE: DOC_SYNC]") else "CODE_FIX"
calls_path = Path({str(calls_file)!r})
calls = json.loads(calls_path.read_text(encoding="utf-8")) if calls_path.exists() else []
attempt = sum(1 for c in calls if c["mode"] == mode) + 1
calls.append({{"mode": mode, "attempt": attempt, "prompt": prompt, "args": args}})
calls_path.write_text(json.dumps(calls, ensure_ascii=False, indent=2), encoding="utf-8")

ws = Path.cwd()
{body_code}
"""
    stub_path.write_text(script, encoding="utf-8")
    stub_path.chmod(stub_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return stub_path, calls_file


def _read_calls(calls_file: Path) -> list[dict]:
    if not calls_file.exists():
        return []
    return json.loads(calls_file.read_text(encoding="utf-8"))


def _mock_observability(
    router: respx.MockRouter,
    *,
    backend_health_codes: list[int] | None = None,
) -> None:
    """監視 API 群をモックする。backend_health_codes の順に /api/health の応答を返す。"""
    codes = list(backend_health_codes or [200])

    for url in [
        "http://envoy:9901/ready",
        "http://frontend:80/healthz",
        "http://backend:8080/api/health",
        "http://grafana:3000/monitor/api/health",
        "http://envoy:8080/",
        "http://envoy:8080/monitor/api/health",
    ]:
        router.get(url).mock(return_value=httpx.Response(200))

    def _health_side_effect(_request: httpx.Request) -> httpx.Response:
        code = codes.pop(0) if len(codes) > 1 else codes[0]
        return httpx.Response(code)

    router.get("http://envoy:8080/api/health").mock(side_effect=_health_side_effect)

    def _prom_handler(request: httpx.Request) -> httpx.Response:
        q = request.url.params.get("query", "")
        if q == "up == 0":
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        if "histogram_quantile" in q:
            val = "100.0"
        elif "clamp_min" in q:
            val = "99.9"
        else:
            val = "0"
        return httpx.Response(
            200,
            json={"status": "success", "data": {"result": [{"value": [1700000000, val]}]}},
        )

    router.get("http://prometheus:9090/api/v1/query").mock(side_effect=_prom_handler)
    router.get("http://loki:3100/loki/api/v1/query_range").mock(
        return_value=httpx.Response(200, json={"data": {"result": []}})
    )
    router.get("http://tempo:3200/api/search").mock(
        return_value=httpx.Response(200, json={"traces": []})
    )


def _make_settings(
    ws: Path,
    claude_bin: Path,
    *,
    max_loops: int = 2,
    claude_timeout_sec: int = 30,
) -> AiopsSettings:
    return AiopsSettings.from_env(
        {
            "WORKSPACE_DIR": str(ws),
            "CLAUDE_BIN": str(claude_bin),
            "REBUILDER_TOKEN": "test-secret-token",
            "MAX_LOOPS": str(max_loops),
            "REMEASURE_WAIT_SEC": "0",
            "CLAUDE_TIMEOUT_SEC": str(claude_timeout_sec),
        }
    )


# --- [N-**] 正常系・リカバリ系 ---


def test_n01_task_happy_path_commits_and_unloads_ollama(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\n// updated\\nfunc Health() string { return "ok" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
else:
    (ws / "README.md").write_text("# Portfolio Updated\\n", encoding="utf-8")
    (ws / "docs/wiki/Home.md").write_text("# Wiki Updated\\n", encoding="utf-8")
""",
    )

    _mock_observability(mock_external_http, backend_health_codes=[200, 200])
    rebuild_route = mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200, text="rebuilt backend\n")
    )
    unload_route = mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200, json={"done": True})
    )

    cfg = _make_settings(ws, stub)
    res = loopdev_flow(settings=cfg, task_input="Update backend health comment")

    assert res.succeeded is True
    assert res.attempts == 1
    assert res.branch is not None and res.branch.startswith("loopdev/")
    assert res.checkpoint_tag is not None
    assert _git(ws, "config", f"branch.{res.branch}.pushRemote") == "no_push"
    assert rebuild_route.call_count == 1
    # CODE_FIX と DOC_SYNC のそれぞれ直後に Ollama アンロードが送られること
    assert unload_route.call_count == 2
    assert json.loads(unload_route.calls[0].request.content)["keep_alive"] == 0
    assert "# Portfolio Updated" in (ws / "README.md").read_text(encoding="utf-8")
    assert "# Wiki Updated" in (ws / "docs/wiki/Home.md").read_text(encoding="utf-8")
    assert len(_read_calls(calls_file)) == 2


def test_n02_recovers_on_second_attempt_with_failure_context(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX" and attempt == 1:
    # 1 回目はテストが落ちる実装を書く
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\nfunc Health() string { return "broken" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
elif mode == "CODE_FIX" and attempt == 2:
    # 2 回目は正常な実装を書く
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\n// fixed on attempt 2\\nfunc Health() string { return "ok" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
""",
    )

    _mock_observability(mock_external_http)
    rebuild_route = mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200, text="ok")
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2)
    res = loopdev_flow(settings=cfg, task_input="Fix backend health")

    assert res.succeeded is True
    assert res.attempts == 2
    assert rebuild_route.call_count == 1

    calls = _read_calls(calls_file)
    code_fix_calls = [c for c in calls if c["mode"] == "CODE_FIX"]
    assert len(code_fix_calls) == 2
    assert "前回ループでの失敗原因" in code_fix_calls[1]["prompt"]
    assert "TestHealth" in code_fix_calls[1]["prompt"]


def test_n03_auto_mode_skips_when_healthy(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(tmp_path, "pass")
    _mock_observability(mock_external_http, backend_health_codes=[200])

    cfg = _make_settings(ws, stub)
    res = loopdev_flow(settings=cfg, auto=True)

    assert res.succeeded is True
    assert res.skipped is True
    assert current_branch(ws) == "main"
    assert _read_calls(calls_file) == []


def test_n04_rollback_and_abort_flows_restore_state_and_rebuild(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    initial_sha = head_sha(ws)
    stub, _ = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\n// v2\\nfunc Health() string { return "ok" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
""",
    )
    _mock_observability(mock_external_http)
    mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200)
    )
    rebuild_all = mock_external_http.post("http://rebuilder:8090/rebuild/all").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub)
    res = loopdev_flow(settings=cfg, task_input="v2 update")
    assert res.succeeded is True
    assert head_sha(ws) != initial_sha

    # 指定リビジョンへ切り戻し＋再ビルドが呼ばれること
    rolled_sha = rollback_flow(settings=cfg, ref=initial_sha)
    assert rolled_sha == initial_sha
    assert "// v2" not in (ws / "app/backend/main.go").read_text(encoding="utf-8")

    # abort で元ブランチへ戻り＋再ビルドが呼ばれること
    restored_branch = abort_flow(settings=cfg)
    assert restored_branch == "main"
    assert current_branch(ws) == "main"
    assert rebuild_all.call_count == 2


# --- [E-**] 各フェーズ失敗の異常系---


def test_e01_dirty_worktree_stops_before_branch_creation(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(tmp_path, "pass")
    (ws / "README.md").write_text("# Uncommitted\n", encoding="utf-8")

    cfg = _make_settings(ws, stub)
    with pytest.raises(GitOpsError, match="未コミットの変更"):
        loopdev_flow(settings=cfg, task_input="should fail early")

    assert current_branch(ws) == "main"
    assert _read_calls(calls_file) == []


def test_e02_claude_no_diff_and_timeout_records_failure_and_unloads(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
if attempt == 1:
    # 差分を作らず非ゼロ終了
    sys.exit(1)
else:
    # 2 回目はタイムアウトさせる
    time.sleep(3)
""",
    )
    _mock_observability(mock_external_http)
    unload_route = mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2, claude_timeout_sec=1)
    res = loopdev_flow(settings=cfg, task_input="handle no diff and timeout")

    assert res.succeeded is False
    assert res.attempts == 2
    assert unload_route.call_count == 2
    assert len(_read_calls(calls_file)) == 2
    assert "タイムアウト" in (cfg.state_dir / "last-failure.txt").read_text(encoding="utf-8")


def test_e03_forbidden_paths_reverted_during_code_fix(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, _ = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\n// safe edit\\nfunc Health() string { return "ok" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
    (ws / "envoy/envoy.yaml").write_text("tampered: true\\n", encoding="utf-8")
    (ws / "app/backend/Dockerfile").write_text("FROM scratch\\n", encoding="utf-8")
    (ws / "docs/wiki/Home.md").write_text("# Premature\\n", encoding="utf-8")
""",
    )
    _mock_observability(mock_external_http)
    mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub)
    res = loopdev_flow(settings=cfg, task_input="safe edit with forbidden writes")

    assert res.succeeded is True
    assert (ws / "envoy/envoy.yaml").read_text(encoding="utf-8") == "static_resources: {}\n"
    assert (ws / "app/backend/Dockerfile").read_text(encoding="utf-8") == "FROM golang:1.24\n"
    assert (ws / "docs/wiki/Home.md").read_text(encoding="utf-8") == "# Wiki v1\n"
    assert "// safe edit" in (ws / "app/backend/main.go").read_text(encoding="utf-8")


def test_e04_unit_test_failure_resets_without_calling_rebuilder(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    initial_sha = head_sha(ws)
    stub, _ = _create_claude_stub(
        tmp_path,
        """
(ws / "app/frontend/build.mjs").write_text("process.exit(1);\\n", encoding="utf-8")
""",
    )
    _mock_observability(mock_external_http)
    rebuild_fe = mock_external_http.post("http://rebuilder:8090/rebuild/frontend").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=1)
    res = loopdev_flow(settings=cfg, task_input="broken frontend build")

    assert res.succeeded is False
    assert rebuild_fe.call_count == 0
    assert head_sha(ws) == initial_sha
    assert (ws / "app/frontend/build.mjs").read_text(encoding="utf-8") == "process.exit(0);\n"


def test_e05_rebuilder_http_error_triggers_rollback(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    initial_sha = head_sha(ws)
    stub, _ = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        f'package main\\n\\n// attempt {attempt}\\nfunc Health() string {{ return "ok" }}\\nfunc main() {{}}\\n',
        encoding="utf-8",
    )
""",
    )
    _mock_observability(mock_external_http)
    # 1 回目の backend 再ビルドは 500 失敗、2 回目は成功させる
    rebuild_be = mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        side_effect=[
            httpx.Response(500, text="docker build failed"),
            httpx.Response(200, text="ok"),
        ]
    )
    rebuild_all = mock_external_http.post("http://rebuilder:8090/rebuild/all").mock(
        return_value=httpx.Response(200, text="recovered")
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2)
    res = loopdev_flow(settings=cfg, task_input="recover from rebuilder 500")

    assert res.succeeded is True
    assert res.attempts == 2
    assert rebuild_be.call_count == 2
    assert rebuild_all.call_count == 1
    assert head_sha(ws) != initial_sha


def test_e06_remeasure_degraded_triggers_rollback_and_recovery_rebuild(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        f'package main\\n\\n// attempt {attempt}\\nfunc Health() string {{ return "ok" }}\\nfunc main() {{}}\\n',
        encoding="utf-8",
    )
""",
    )
    # 初期診断=200、1 回目再計測=503 (DEGRADED)、2 回目再計測=200 (OK)
    _mock_observability(mock_external_http, backend_health_codes=[200, 503, 200])
    rebuild_be = mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200)
    )
    rebuild_all = mock_external_http.post("http://rebuilder:8090/rebuild/all").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2)
    res = loopdev_flow(settings=cfg, task_input="fix degraded endpoint")

    assert res.succeeded is True
    assert res.attempts == 2
    assert rebuild_be.call_count == 2
    assert rebuild_all.call_count == 1
    code_fix_calls = [c for c in _read_calls(calls_file) if c["mode"] == "CODE_FIX"]
    assert "probe_failed(via_envoy_backend:503)" in code_fix_calls[1]["prompt"]


def test_e07_doc_sync_corruption_preserves_staged_code(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    stub, _ = _create_claude_stub(
        tmp_path,
        """
if mode == "CODE_FIX":
    (ws / "app/backend/main.go").write_text(
        'package main\\n\\n// verified code\\nfunc Health() string { return "ok" }\\nfunc main() {}\\n',
        encoding="utf-8",
    )
else:
    # DOC_SYNC でコード改変と許可外ファイル改変を試みる
    (ws / "app/backend/main.go").write_text("CORRUPTED BY DOC SYNC", encoding="utf-8")
    (ws / "envoy/envoy.yaml").write_text("corrupted", encoding="utf-8")
    (ws / "README.md").write_text("# Valid Doc Sync\\n", encoding="utf-8")
    sys.exit(1)
""",
    )
    _mock_observability(mock_external_http)
    mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub)
    res = loopdev_flow(settings=cfg, task_input="protect code during doc sync")

    assert res.succeeded is True
    assert "// verified code" in (ws / "app/backend/main.go").read_text(encoding="utf-8")
    assert "CORRUPTED" not in (ws / "app/backend/main.go").read_text(encoding="utf-8")
    assert (ws / "envoy/envoy.yaml").read_text(encoding="utf-8") == "static_resources: {}\n"
    assert (ws / "README.md").read_text(encoding="utf-8") == "# Valid Doc Sync\n"


# --- [L-**] ループ回数超過 ---


def test_l01_max_loops_exceeded_on_unit_test_failure(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    initial_sha = head_sha(ws)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
(ws / "app/backend/main.go").write_text(
    'package main\\n\\nfunc Health() string { return "still-broken" }\\nfunc main() {}\\n',
    encoding="utf-8",
)
""",
    )
    _mock_observability(mock_external_http)
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2)
    res = loopdev_flow(settings=cfg, task_input="always failing unit test")

    assert res.succeeded is False
    assert res.attempts == 2
    assert len(_read_calls(calls_file)) == 2
    assert head_sha(ws) == initial_sha
    assert _git(ws, "status", "--porcelain") == ""
    assert _git(ws, "tag", "-l", "loopdev-step-*") == ""
    assert load_state(cfg).last_good_sha == initial_sha
    assert (cfg.state_dir / "last-failure.txt").is_file()


def test_l02_max_loops_exceeded_on_remeasure_degraded(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    ws = _create_test_workspace(tmp_path)
    initial_sha = head_sha(ws)
    stub, calls_file = _create_claude_stub(
        tmp_path,
        """
(ws / "app/backend/main.go").write_text(
    f'package main\\n\\n// attempt {attempt}\\nfunc Health() string {{ return "ok" }}\\nfunc main() {{}}\\n',
    encoding="utf-8",
)
""",
    )
    # 初期診断は 200、以降の再計測は毎回 503 (DEGRADED)
    _mock_observability(mock_external_http, backend_health_codes=[200, 503, 503])
    rebuild_be = mock_external_http.post("http://rebuilder:8090/rebuild/backend").mock(
        return_value=httpx.Response(200)
    )
    rebuild_all = mock_external_http.post("http://rebuilder:8090/rebuild/all").mock(
        return_value=httpx.Response(200)
    )
    mock_external_http.post("http://ollama:11434/api/generate").mock(
        return_value=httpx.Response(200)
    )

    cfg = _make_settings(ws, stub, max_loops=2)
    res = loopdev_flow(settings=cfg, task_input="always degraded after deploy")

    assert res.succeeded is False
    assert res.attempts == 2
    assert len(_read_calls(calls_file)) == 2
    assert rebuild_be.call_count == 2
    # 各ループの再計測失敗ごとに復旧用リビルドが呼ばれること
    assert rebuild_all.call_count == 2
    assert head_sha(ws) == initial_sha
    assert _git(ws, "tag", "-l", "loopdev-step-*") == ""
