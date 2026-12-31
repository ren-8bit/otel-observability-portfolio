from __future__ import annotations

from collections.abc import Iterator

import pytest
import respx

from prefect.testing.utilities import prefect_test_harness


@pytest.fixture(scope="session", autouse=True)
def prefect_session_harness() -> Iterator[None]:
    """テスト実行全体で Prefect の一時サーバーを 1 回だけ起動・共有する。"""
    with prefect_test_harness():
        yield


@pytest.fixture
def mock_external_http() -> Iterator[respx.MockRouter]:
    """Prefect 内部通信を通過させつつ、外部 HTTP 通信のみモックするルーター。"""
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        router.route(host="localhost").pass_through()
        yield router
