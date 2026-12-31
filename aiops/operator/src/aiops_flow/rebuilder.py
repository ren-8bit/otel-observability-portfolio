from __future__ import annotations

from collections.abc import Sequence
import time

import httpx
from pydantic import BaseModel

from aiops_flow.config import AiopsSettings


class RebuilderError(RuntimeError):
    """rebuilder API の呼び出し失敗を表す例外。"""


class RebuildResult(BaseModel):
    endpoint: str
    status_code: int
    output: str


def resolve_rebuild_endpoint(targets: Sequence[str]) -> str:
    normalized = {t.strip() for t in targets if t.strip()}
    if normalized == {"backend"}:
        return "/rebuild/backend"
    if normalized == {"frontend"}:
        return "/rebuild/frontend"
    if normalized in ({"backend", "frontend"}, {"all"}):
        return "/rebuild/all"
    raise RebuilderError(f"許可されていない再ビルド対象です: {sorted(normalized)}")


def trigger_rebuild(
    settings: AiopsSettings,
    targets: Sequence[str],
) -> RebuildResult:
    endpoint = resolve_rebuild_endpoint(targets)
    if not settings.rebuilder_token.strip():
        raise RebuilderError("REBUILDER_TOKEN が未設定のため rebuilder を呼び出せません。")

    url = f"{settings.rebuilder_url.rstrip('/')}{endpoint}"
    headers = {"X-Rebuilder-Token": settings.rebuilder_token}

    try:
        with httpx.Client(timeout=settings.rebuilder_timeout_sec) as client:
            resp = client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        raise RebuilderError(f"rebuilder への接続に失敗しました ({endpoint}): {exc}") from exc

    # テストケース [N-04] でディレクトリ未設定への暫定対応のため
    if settings.run_log_dir != None:
        settings.run_log_dir.mkdir(parents=True, exist_ok=True)
        (settings.run_log_dir / "last-rebuild.log").write_text(resp.text, encoding="utf-8")
    else:
        pass

    if resp.status_code != 200:
        tail = "\n".join(resp.text.splitlines()[-30:])
        raise RebuilderError(
            f"rebuilder の呼び出しに失敗しました (endpoint={endpoint}, HTTP {resp.status_code}):\n{tail}"
        )

    return RebuildResult(
        endpoint=endpoint,
        status_code=resp.status_code,
        output=resp.text,
    )


def unload_ollama_model(settings: AiopsSettings) -> bool:
    """推論完了後に Ollama からモデルを解放し、後続のビルド用にメモリを空ける。"""
    url = f"{settings.ollama_api_url.rstrip('/')}/api/generate"
    payload = {"model": settings.active_model, "keep_alive": 0}
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(url, json=payload)
        return 200 <= resp.status_code < 300
    except httpx.HTTPError:
        return False


def warmup_and_wait(
    settings: AiopsSettings,
    *,
    wait_sec: int | None = None,
) -> None:
    effective_wait = settings.remeasure_wait_sec if wait_sec is None else wait_sec
    if effective_wait <= 0:
        return

    envoy_base = settings.envoy_base_url.rstrip("/")
    with httpx.Client(timeout=3.0) as client:
        for _ in range(3):
            try:
                client.get(f"{envoy_base}/")
            except httpx.HTTPError:
                pass
            try:
                client.get(
                    f"{envoy_base}/api/health",
                    headers={"X-Portfolio-Client": "fe-spa"},
                )
            except httpx.HTTPError:
                pass
            time.sleep(2)

    remain = effective_wait - 6
    if remain > 0:
        time.sleep(remain)
