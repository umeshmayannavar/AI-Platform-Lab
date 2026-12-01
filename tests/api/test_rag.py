"""Service-independent tests for the RAG API."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ai_platform.api.dependencies import get_rag_service
from ai_platform.config import settings
from src.main import app


client = TestClient(app)


def test_rag_uses_the_rag_service(monkeypatch):
    monkeypatch.setitem(
        app.dependency_overrides,
        get_rag_service,
        lambda: SimpleNamespace(answer=lambda _question: "test answer"),
    )

    response = client.post(
        "/rag",
        json={
            "question": "What is Kubernetes?",
        },
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    assert response.status_code == 200

    body = response.json()

    assert body == {"answer": "test answer"}


def test_rag_validation():

    response = client.post(
        "/rag",
        json={
            "question": "",
        },
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    assert response.status_code == 422
