"""Tests for API liveness and dependency readiness endpoints."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from ai_platform.api import readiness
from ai_platform.api import routes
from ai_platform.config import settings
from src.main import app


client = TestClient(app)


def install_mock_http_client(monkeypatch, outcomes):
    calls = []
    client_options = []

    class MockAsyncClient:
        def __init__(self, **kwargs):
            client_options.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, url):
            calls.append(url)
            name = "litellm" if url.endswith("/health/readiness") else "qdrant"
            outcome = outcomes[name]
            if outcome == "hang":
                await asyncio.Event().wait()
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(is_success=200 <= outcome < 300)

    monkeypatch.setattr(readiness.httpx, "AsyncClient", MockAsyncClient)
    return calls, client_options


def test_root():
    response = client.get(
        "/",
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "AI Platform Lab"
    assert response.json()["status"] == "running"


def test_health_returns_liveness_without_readiness_probes(monkeypatch):
    def fail_if_called():
        raise AssertionError("liveness must not probe dependencies")

    monkeypatch.setattr(routes, "check_dependencies", fail_if_called)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_ready_when_both_dependencies_are_healthy(monkeypatch):
    calls, client_options = install_mock_http_client(
        monkeypatch,
        {"litellm": 200, "qdrant": 200},
    )

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "dependencies": {"litellm": "ok", "qdrant": "ok"},
    }
    assert len(calls) == 2
    assert calls[0].endswith("/health/readiness")
    assert calls[1].endswith("/readyz")
    assert client_options[0]["timeout"].connect == readiness.REQUEST_TIMEOUT_SECONDS


def test_litellm_failure_returns_service_unavailable(monkeypatch):
    install_mock_http_client(monkeypatch, {"litellm": 503, "qdrant": 200})

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "unavailable", "qdrant": "ok"},
    }


def test_qdrant_failure_returns_service_unavailable(monkeypatch):
    install_mock_http_client(monkeypatch, {"litellm": 200, "qdrant": 500})

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "ok", "qdrant": "unavailable"},
    }


def test_both_dependency_failures_return_service_unavailable(monkeypatch):
    install_mock_http_client(monkeypatch, {"litellm": 503, "qdrant": 503})

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "unavailable", "qdrant": "unavailable"},
    }


def test_readiness_recovers_after_dependency_becomes_healthy(monkeypatch):
    install_mock_http_client(monkeypatch, {"litellm": 503, "qdrant": 200})

    unavailable_response = client.get("/ready")

    install_mock_http_client(monkeypatch, {"litellm": 200, "qdrant": 200})
    ready_response = client.get("/ready")

    assert unavailable_response.status_code == 503
    assert ready_response.status_code == 200
    assert ready_response.json() == {
        "status": "ready",
        "dependencies": {"litellm": "ok", "qdrant": "ok"},
    }


def test_connection_error_response_does_not_expose_error_details(monkeypatch):
    sensitive_message = "private host and credential details"
    request = httpx.Request("GET", "http://user:secret@private-host/health/readiness")
    install_mock_http_client(
        monkeypatch,
        {
            "litellm": httpx.ConnectError(sensitive_message, request=request),
            "qdrant": 200,
        },
    )

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "unavailable", "qdrant": "ok"},
    }
    assert sensitive_message not in response.text
    assert "private-host" not in response.text
    assert "secret" not in response.text


def test_unexpected_probe_exception_returns_unavailable_without_details(monkeypatch):
    sensitive_message = "unexpected internal probe detail"
    install_mock_http_client(
        monkeypatch,
        {
            "litellm": RuntimeError(sensitive_message),
            "qdrant": 200,
        },
    )

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "unavailable", "qdrant": "ok"},
    }
    assert sensitive_message not in response.text


def test_dependency_request_timeout_returns_unavailable(monkeypatch):
    request = httpx.Request("GET", "http://litellm/health/readiness")
    install_mock_http_client(
        monkeypatch,
        {
            "litellm": httpx.ReadTimeout("probe timed out", request=request),
            "qdrant": 200,
        },
    )

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "unavailable", "qdrant": "ok"},
    }


def test_overall_timeout_marks_only_unfinished_probe_unavailable(monkeypatch):
    monkeypatch.setattr(readiness, "OVERALL_TIMEOUT_SECONDS", 0.02)
    install_mock_http_client(monkeypatch, {"litellm": 200, "qdrant": "hang"})

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"litellm": "ok", "qdrant": "unavailable"},
    }


def test_dependency_probes_run_concurrently(monkeypatch):
    both_started = asyncio.Event()
    started = 0

    class ConcurrentMockClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _url):
            nonlocal started
            started += 1
            if started == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=1)
            return SimpleNamespace(is_success=True)

    monkeypatch.setattr(readiness.httpx, "AsyncClient", ConcurrentMockClient)

    response = client.get("/ready")

    assert response.status_code == 200
    assert started == 2


def test_parent_cancellation_cleans_up_both_probe_tasks(monkeypatch):
    async def run_cancellation_case():
        both_started = asyncio.Event()
        probe_tasks = set()
        cancelled_tasks = set()

        class BlockingMockClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def get(self, _url):
                task = asyncio.current_task()
                probe_tasks.add(task)
                if len(probe_tasks) == 2:
                    both_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled_tasks.add(task)
                    raise

        monkeypatch.setattr(readiness.httpx, "AsyncClient", BlockingMockClient)
        parent = asyncio.create_task(routes.ready())
        await asyncio.wait_for(both_started.wait(), timeout=1)

        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent

        assert len(probe_tasks) == 2
        assert cancelled_tasks == probe_tasks
        assert all(task.done() for task in probe_tasks)
        assert all(task.cancelled() for task in probe_tasks)

    asyncio.run(run_cancellation_case())
