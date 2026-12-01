"""Service-independent tests for API authentication and public endpoints."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ai_platform.api import routes
from ai_platform.api.app import create_app
from ai_platform.api.dependencies import get_llm_service
from ai_platform.api.dependencies import get_rag_service
from ai_platform.config import settings
from src.main import app as main_app


APPLICATIONS = [
    pytest.param(main_app, id="main-entry-point"),
    pytest.param(create_app(), id="app-factory"),
]
PROTECTED_REQUESTS = [
    pytest.param("GET", "/", None, id="root"),
    pytest.param("POST", "/chat", {"prompt": "hello"}, id="chat"),
    pytest.param("POST", "/rag", {"question": "hello"}, id="rag"),
]


@pytest.fixture(params=APPLICATIONS)
def app_client(request):
    application = request.param
    with TestClient(application) as test_client:
        yield application, test_client


def _request(client, method: str, path: str, payload: dict | None, key: str | None):
    headers = {"Authorization": f"Bearer {key}"} if key is not None else None
    return client.request(method, path, json=payload, headers=headers)


@pytest.mark.parametrize(("method", "path", "payload"), PROTECTED_REQUESTS)
def test_missing_and_invalid_credentials_return_same_generic_401(
    app_client, method, path, payload, caplog
):
    _application, client = app_client

    missing = _request(client, method, path, payload, None)
    invalid = _request(client, method, path, payload, "wrong-test-key")
    malformed = client.request(
        method,
        path,
        json=payload,
        headers={"Authorization": "Bearer"},
    )
    wrong_scheme = client.request(
        method,
        path,
        json=payload,
        headers={"Authorization": "Basic wrong-test-key"},
    )

    assert missing.status_code == invalid.status_code == malformed.status_code == 401
    assert wrong_scheme.status_code == 401
    responses = (missing, invalid, malformed, wrong_scheme)
    expected_error = {
        "code": "authentication_failed",
        "message": "Authentication failed.",
    }
    for response in responses:
        body = response.json()["error"]
        assert {key: body[key] for key in expected_error} == expected_error
        assert body["request_id"] == response.headers["x-request-id"]
        assert response.headers["www-authenticate"] == "Bearer"
    credential_leaked = any(
        secret in response.text
        for response in responses
        for secret in (settings.api_auth_key, "wrong-test-key")
    )
    assert not credential_leaked
    assert all("Bearer" not in response.text for response in responses)
    credential_logged = any(
        secret in caplog.text
        for secret in (settings.api_auth_key, "wrong-test-key")
    )
    assert not credential_logged


@pytest.mark.parametrize(("method", "path", "payload"), PROTECTED_REQUESTS)
def test_valid_credentials_allow_protected_routes(
    app_client, monkeypatch, method, path, payload
):
    application, client = app_client
    monkeypatch.setitem(
        application.dependency_overrides,
        get_llm_service,
        lambda: SimpleNamespace(generate=lambda _prompt: "test response"),
    )
    monkeypatch.setitem(
        application.dependency_overrides,
        get_rag_service,
        lambda: SimpleNamespace(answer=lambda _question: "test answer"),
    )

    response = _request(client, method, path, payload, settings.api_auth_key)

    assert response.status_code == 200


def test_health_readiness_and_metrics_remain_public(app_client, monkeypatch):
    _application, client = app_client

    async def healthy_dependencies():
        return {"litellm": True, "qdrant": True}

    monkeypatch.setattr(routes, "check_dependencies", healthy_dependencies)

    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/metrics").status_code == 200


def test_docs_routes_remain_available_and_openapi_advertises_bearer_auth(app_client):
    _application, client = app_client

    docs = client.get("/docs")
    redoc = client.get("/redoc")
    openapi_response = client.get("/openapi.json")

    assert docs.status_code == redoc.status_code == openapi_response.status_code == 200
    assert "swagger-ui" in docs.text
    assert "redoc" in redoc.text.lower()

    schema = openapi_response.json()
    security_schemes = schema["components"]["securitySchemes"]
    assert security_schemes["BearerAuth"] == {"type": "http", "scheme": "bearer"}

    for path, method in (("/", "get"), ("/chat", "post"), ("/rag", "post")):
        assert schema["paths"][path][method]["security"] == [{"BearerAuth": []}]

    for path, method in (("/health", "get"), ("/ready", "get"), ("/metrics", "get")):
        assert "security" not in schema["paths"][path][method]

    credential_leaked = settings.api_auth_key in openapi_response.text
    assert not credential_leaked
