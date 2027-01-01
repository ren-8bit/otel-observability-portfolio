import httpx
import respx
from pathlib import Path

from aiops_flow.config import AiopsSettings
from aiops_flow.flows import environment_check_flow

def test_environment_check_flow_with_mocked_endpoints(
    tmp_path: Path,
    mock_external_http: respx.MockRouter,
) -> None:
    mock_external_http.get("http://prefect-server:4200/api/health").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://ollama:11434/api/tags").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://rebuilder:8090/health").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://prometheus:9090/-/ready").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://loki:3100/ready").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://tempo:3200/ready").mock(return_value=httpx.Response(200))
    mock_external_http.get("http://envoy:9901/ready").mock(return_value=httpx.Response(200))

    cfg = AiopsSettings.from_env({"WORKSPACE_DIR": str(tmp_path)})
    result = environment_check_flow(settings=cfg, skip_network=False)

    assert result["toolchains"]["git"] != "MISSING"
    assert all(code == "200" for code in result["endpoints"].values())
