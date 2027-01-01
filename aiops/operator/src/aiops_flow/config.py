from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
import subprocess

from pydantic import BaseModel, ConfigDict, Field


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_words(raw: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if raw is None or raw.strip() == "":
        return default
    return tuple(part for part in raw.split() if part)


class AiopsSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    workspace_dir: Path = Field(default=Path("/workspace"))
    state_dir: Path = Field(default=Path("/workspace/loopdev"))
    cleanup_target_dir: Path = Field(default=Path("/workspace/loopdev"))
    run_log_dir: Path | None = None

    # 監視 API と合否判定の閾値
    prometheus_url: str = "http://prometheus:9090"
    loki_url: str = "http://loki:3100"
    tempo_url: str = "http://tempo:3200"
    envoy_base_url: str = "http://envoy:8080"
    envoy_direct_url: str = "http://envoy:9901/ready"
    frontend_direct_url: str = "http://frontend:80/healthz"
    backend_direct_url: str = "http://backend:8080/api/health"
    grafana_direct_url: str = "http://grafana:3000/monitor/api/health"

    prom_window: str = "5m"
    lookback_seconds: int = 900
    slo_threshold_percent: float = 99.0
    p99_threshold_ms: float = 500.0
    max_log_lines: int = 10
    max_traces: int = 5
    http_timeout_sec: float = 4.0

    # LLM・Claude Code・Rebuilder 接続設定
    active_model: str = "loopdev-coder"
    ollama_api_url: str = "http://ollama:11434"
    claude_bin: str = "claude"
    claude_timeout_sec: int = 600
    rebuilder_url: str = "http://rebuilder:8090"
    rebuilder_token: str = ""
    rebuilder_timeout_sec: float = 320.0

    # LoopDev 反復設定
    max_loops: int = 3
    remeasure_wait_sec: int = 25
    remeasure_prom_window: str = "2m"
    skip_doc_sync: bool = False

    # ディレクトリ・ブランチ整理の保持設定
    keep_count: int = 5
    keep_dir_count: int = 5
    keep_branch_count: int = 5
    dir_sort_by: str = "mtime"
    branch_patterns: tuple[str, ...] = ("loopdev/*", "aiops/*")
    protected_branches: tuple[str, ...] = (
        "main",
        "master",
        "develop",
        "production",
        "staging",
    )
    clean_submodule_branches: bool = True
    force_branch_delete: bool = True

    prefect_api_url: str = "http://prefect-server:4200/api"

    @property
    def effective_log_dir(self) -> Path:
        return self.run_log_dir or self.state_dir

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> AiopsSettings:
        env = os.environ if environ is None else environ

        try:
            git_root_dir = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True, timeout=5)
            default_ws = Path(git_root_dir.stdout.strip()) or Path(__file__).resolve().parents[4]
        except subprocess.TimeoutExpired as e:
            print(f"タイムアウトしました（{e.timeout}秒）")
            return None
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            print(f"コマンドが失敗しました（終了コード: {e.returncode}）")
            print(f"エラー詳細: {e.stderr}")
            return None

        ws_raw = env.get("WORKSPACE_DIR", "").strip()
        workspace_dir = Path(ws_raw) if ws_raw else default_ws

        state_raw = env.get("AIOPS_STATE_DIR", "").strip()
        state_dir = Path(state_raw) if state_raw else workspace_dir / "loopdev"

        run_log_raw = env.get("AIOPS_RUN_LOG_DIR", "").strip()
        run_log_dir = Path(run_log_raw).resolve() if run_log_raw else None

        loopdev_dir_raw = env.get("LOOPDEV_DIR", "").strip()
        if loopdev_dir_raw:
            cleanup_dir = Path(loopdev_dir_raw)
        elif (workspace_dir / "loopdev").is_dir():
            cleanup_dir = workspace_dir / "loopdev"
        else:
            cleanup_dir = state_dir

        keep_base = int(env.get("KEEP_COUNT") or 5)
        keep_dir = int(env.get("KEEP_DIR_COUNT") or keep_base)
        keep_branch = int(env.get("KEEP_BRANCH_COUNT") or keep_base)

        ollama_url = (
            env.get("OLLAMA_API_URL")
            or env.get("ANTHROPIC_BASE_URL")
            or "http://ollama:11434"
        )

        return cls(
            workspace_dir=workspace_dir,
            state_dir=state_dir,
            cleanup_target_dir=cleanup_dir,
            run_log_dir=run_log_dir,
            prometheus_url=env.get("PROMETHEUS_URL") or "http://prometheus:9090",
            loki_url=env.get("LOKI_URL") or "http://loki:3100",
            tempo_url=env.get("TEMPO_URL") or "http://tempo:3200",
            envoy_base_url=env.get("ENVOY_BASE_URL") or "http://envoy:8080",
            envoy_direct_url=env.get("ENVOY_DIRECT_URL") or "http://envoy:9901/ready",
            frontend_direct_url=env.get("FRONTEND_DIRECT_URL") or "http://frontend:80/healthz",
            backend_direct_url=env.get("BACKEND_DIRECT_URL") or "http://backend:8080/api/health",
            grafana_direct_url=env.get("GRAFANA_DIRECT_URL") or "http://grafana:3000/monitor/api/health",
            prom_window=env.get("PROM_WINDOW") or "5m",
            lookback_seconds=int(env.get("LOOKBACK_SECONDS") or 900),
            slo_threshold_percent=float(env.get("SLO_THRESHOLD_PERCENT") or 99.0),
            p99_threshold_ms=float(env.get("P99_THRESHOLD_MS") or 500.0),
            max_log_lines=int(env.get("MAX_LOG_LINES") or 10),
            max_traces=int(env.get("MAX_TRACES") or 5),
            http_timeout_sec=float(
                env.get("AIOPS_HTTP_TIMEOUT_SEC") or env.get("CURL_TIMEOUT") or 4.0
            ),
            active_model=env.get("AIOPS_ACTIVE_MODEL") or "loopdev-coder",
            ollama_api_url=ollama_url,
            claude_bin=env.get("CLAUDE_BIN") or "claude",
            claude_timeout_sec=int(env.get("CLAUDE_TIMEOUT_SEC") or 600),
            rebuilder_url=env.get("REBUILDER_URL") or "http://rebuilder:8090",
            rebuilder_token=env.get("REBUILDER_TOKEN") or "",
            rebuilder_timeout_sec=float(env.get("REBUILDER_TIMEOUT_SEC") or 320.0),
            max_loops=int(env.get("MAX_LOOPS") or 3),
            remeasure_wait_sec=int(env.get("REMEASURE_WAIT_SEC") or 25),
            remeasure_prom_window=env.get("REMEASURE_PROM_WINDOW") or "2m",
            skip_doc_sync=_parse_bool(env.get("SKIP_DOC_SYNC"), default=False),
            keep_count=keep_base,
            keep_dir_count=keep_dir,
            keep_branch_count=keep_branch,
            dir_sort_by=env.get("DIR_SORT_BY") or "mtime",
            branch_patterns=_parse_words(env.get("BRANCH_PATTERNS"), ("loopdev/*", "aiops/*")),
            protected_branches=_parse_words(
                env.get("PROTECTED_BRANCHES"),
                ("main", "master", "develop", "production", "staging"),
            ),
            clean_submodule_branches=_parse_bool(
                env.get("CLEAN_SUBMODULE_BRANCHES"), default=True
            ),
            force_branch_delete=_parse_bool(env.get("FORCE_BRANCH_DELETE"), default=True),
            prefect_api_url=env.get("PREFECT_API_URL") or "http://prefect-server:4200/api",
        )
