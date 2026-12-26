"""Pruebas base del servicio ube-copilot-hitl."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loguru import logger

from ube_copilot_hitl.config import Settings
from ube_copilot_hitl.logging import configure_logging
from ube_copilot_hitl.main import create_app


@pytest.fixture
def client() -> TestClient:
    settings = Settings(app_env="test", log_level="DEBUG")
    return TestClient(create_app(settings))


def test_root_returns_service_metadata(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "ube-copilot-hitl"
    assert body["environment"] == "test"
    assert "X-Request-ID" in response.headers


def test_health_endpoint(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["persistence"] == {"backend": "memory", "available": True}
    assert body["catalog"]["loaded"] is True
    assert body["catalog"]["programs"] > 0
    assert body["warnings"] == []


def test_health_warns_when_catalog_is_missing(tmp_path: Path) -> None:
    settings = Settings(app_env="test", catalog_data_dir=str(tmp_path))
    response = TestClient(create_app(settings)).get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["catalog"]["loaded"] is False
    assert body["warnings"] == ["catalog_not_loaded"]


def test_metrics_endpoint_exposes_prometheus_metrics(client: TestClient) -> None:
    client.get("/health")
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    text = response.text
    assert "http_requests_total" in text
    assert "http_request_duration_seconds" in text
    assert 'path="/health"' in text


def test_settings_loads_dotenv_and_masks_secrets(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "APP_NAME=test-service\nPOSTGRES_PASSWORD=s3cr3t/with+chars\nREDIS_PASSWORD=redis-pass\n",
        encoding="utf-8",
    )
    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.app_name == "test-service"
    assert settings.postgres_password.get_secret_value() == "s3cr3t/with+chars"
    assert "s3cr3t/with+chars" not in repr(settings.postgres_password)
    assert "s3cr3t%2Fwith%2Bchars" in settings.database_url
    assert ":redis-pass@" in settings.redis_url


def test_structured_json_logging(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="INFO", service="ube-copilot-hitl", environment="test")
    logger.bind(request_id="req-123").info("hello_structured")
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["level"] == "INFO"
    assert payload["service"] == "ube-copilot-hitl"
    assert payload["environment"] == "test"
    assert payload["message"] == "hello_structured"
    assert payload["request_id"] == "req-123"
