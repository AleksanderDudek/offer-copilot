from fastapi.testclient import TestClient

from agentkit.llm.config import ModelsConfig
from app.main import create_app


def test_get_models_reports_effective_config(fake_config: ModelsConfig) -> None:
    client = TestClient(create_app(), base_url="http://localhost", client=("127.0.0.1", 50000))
    body = client.get("/models").json()
    assert body["valid"] is True
    assert body["tasks"]["review"]["model"] == "fake:primary"
    assert body["tasks"]["review"]["temperature"] is None
    body = client.get("/models", params={"profile": "jsononly"}).json()
    assert body["tasks"]["review"]["model"] == "fake:json-only"
    body = client.get("/models", params={"profile": "nope"}).json()
    assert "unknown model profile" in body["error"]
