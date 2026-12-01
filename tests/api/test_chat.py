"""Service-independent tests for the Chat API."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ai_platform.api.dependencies import get_llm_service
from ai_platform.config import settings
from src.main import app


client = TestClient(app)


def test_chat_uses_the_llm_service(monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides,
        get_llm_service,
        lambda: SimpleNamespace(generate=lambda _prompt: "test response"),
    )

    response = client.post(
        "/chat",
        json={
            "prompt": "Say hello.",
        },
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    assert response.status_code == 200

    body = response.json()

    assert body == {"response": "test response"}


def test_chat_validation():

    response = client.post(
        "/chat",
        json={
            "prompt": "",
        },
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    assert response.status_code == 422
