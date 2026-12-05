"""Service-independent tests for bounded inference admission."""

import asyncio
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from ai_platform.api import routes
from ai_platform.api.app import create_app
from ai_platform.api.dependencies import get_llm_service
from ai_platform.api.dependencies import get_rag_service
from ai_platform.api.workload import InferenceAdmissionController
from ai_platform.config import settings
from src.main import app as main_app


APPLICATIONS = [
    pytest.param(main_app, id="main-entry-point"),
    pytest.param(create_app(), id="app-factory"),
]


def _new_app(
    *,
    max_concurrent: int = 1,
    max_waiting: int = 1,
    admission_timeout: float = 0.5,
):
    app = create_app()
    app.state.inference_admission = InferenceAdmissionController(
        max_concurrent_requests=max_concurrent,
        max_waiting_requests=max_waiting,
        admission_timeout_seconds=admission_timeout,
    )
    return app


def _install_services(app, *, generate, answer):
    app.dependency_overrides[get_llm_service] = lambda: SimpleNamespace(
        generate=generate
    )
    app.dependency_overrides[get_rag_service] = lambda: SimpleNamespace(
        answer=answer
    )


def _metric_value(name: str) -> float:
    return REGISTRY.get_sample_value(name) or 0.0


def _waiter_count(controller: InferenceAdmissionController) -> int:
    return controller.waiting_requests


async def _wait_until(predicate, *, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("Condition was not reached before the test deadline")
        await asyncio.sleep(0.005)


async def _wait_for_event(event: threading.Event, *, timeout: float = 1.0) -> None:
    completed = await asyncio.to_thread(event.wait, timeout)
    assert completed, "Synchronous inference did not start in time"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.api_auth_key}"}


def test_shared_chat_rag_capacity_and_maximum_active_inference():
    app = _new_app(max_concurrent=1, max_waiting=1, admission_timeout=2.0)
    controller = app.state.inference_admission
    first_started = threading.Event()
    release_first = threading.Event()
    rag_started = threading.Event()
    active_lock = threading.Lock()
    active = 0
    maximum_active = 0

    def work(started: threading.Event, result: str) -> str:
        nonlocal active, maximum_active
        with active_lock:
            active += 1
            maximum_active = max(maximum_active, active)
        started.set()
        release_first.wait(3)
        with active_lock:
            active -= 1
        return result

    _install_services(
        app,
        generate=lambda _prompt: work(first_started, "chat"),
        answer=lambda _question: work(rag_started, "rag"),
    )
    gauge_before = _metric_value("ai_platform_inference_in_flight")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            chat_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "test"}, headers=_headers())
            )
            await _wait_for_event(first_started)
            rag_task = asyncio.create_task(
                client.post("/rag", json={"question": "test"}, headers=_headers())
            )
            await _wait_until(lambda: _waiter_count(controller) == 1)
            assert not rag_started.is_set()
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1

            release_first.set()
            chat_response, rag_response = await asyncio.gather(chat_task, rag_task)
            return chat_response, rag_response

    chat_response, rag_response = asyncio.run(scenario())

    assert chat_response.status_code == rag_response.status_code == 200
    assert maximum_active == 1
    assert rag_started.is_set()
    assert controller.waiting_requests == 0
    assert _metric_value("ai_platform_inference_in_flight") == gauge_before


def test_configured_limit_allows_two_active_requests_but_not_a_third():
    app = _new_app(max_concurrent=2, max_waiting=1, admission_timeout=2.0)
    controller = app.state.inference_admission
    first_two_started = threading.Event()
    release = threading.Event()
    active_lock = threading.Lock()
    active = 0
    maximum_active = 0

    def blocking_work(_value):
        nonlocal active, maximum_active
        with active_lock:
            active += 1
            maximum_active = max(maximum_active, active)
            if active == 2:
                first_two_started.set()
        release.wait(3)
        with active_lock:
            active -= 1
        return "done"

    _install_services(app, generate=blocking_work, answer=blocking_work)
    gauge_before = _metric_value("ai_platform_inference_in_flight")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            first = asyncio.create_task(
                client.post("/chat", json={"prompt": "one"}, headers=_headers())
            )
            second = asyncio.create_task(
                client.post("/rag", json={"question": "two"}, headers=_headers())
            )
            await _wait_for_event(first_two_started)
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 2

            third = asyncio.create_task(
                client.post("/chat", json={"prompt": "three"}, headers=_headers())
            )
            await _wait_until(lambda: _waiter_count(controller) == 1)
            assert maximum_active == 2

            release.set()
            responses = await asyncio.gather(first, second, third)
            return responses

    responses = asyncio.run(scenario())
    assert [response.status_code for response in responses] == [200, 200, 200]
    assert maximum_active == 2
    assert _metric_value("ai_platform_inference_in_flight") == gauge_before


def test_full_waiting_queue_rejects_immediately_with_retry_after(monkeypatch):
    app = _new_app(max_concurrent=1, max_waiting=1, admission_timeout=1.0)
    controller = app.state.inference_admission
    started = threading.Event()
    release = threading.Event()

    def blocking_work(_value):
        started.set()
        release.wait(3)
        return "done"

    llm_service_constructions = []

    def make_llm_service():
        llm_service_constructions.append(1)
        return SimpleNamespace(generate=blocking_work)

    monkeypatch.setitem(app.dependency_overrides, get_llm_service, make_llm_service)
    monkeypatch.setitem(
        app.dependency_overrides,
        get_rag_service,
        lambda: SimpleNamespace(answer=blocking_work),
    )
    gauge_before = _metric_value("ai_platform_inference_in_flight")
    rejected_before = _metric_value("ai_platform_inference_rejected_total")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "one"}, headers=_headers())
            )
            await _wait_for_event(started)
            waiter_task = asyncio.create_task(
                client.post("/rag", json={"question": "two"}, headers=_headers())
            )
            await _wait_until(lambda: _waiter_count(controller) == 1)

            rejected = await client.post(
                "/chat", json={"prompt": "three"}, headers=_headers()
            )
            assert rejected.status_code == 503
            assert rejected.headers["retry-after"] == "1"
            assert rejected.json()["error"]["code"] == "service_unavailable"
            assert rejected.json()["error"]["request_id"] == rejected.headers[
                "x-request-id"
            ]
            assert len(llm_service_constructions) == 1
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1
            assert (
                _metric_value("ai_platform_inference_rejected_total")
                == rejected_before + 1
            )

            release.set()
            return await asyncio.gather(active_task, waiter_task)

    active_response, waiting_response = asyncio.run(scenario())
    assert active_response.status_code == waiting_response.status_code == 200
    assert controller.waiting_requests == 0
    assert _metric_value("ai_platform_inference_in_flight") == gauge_before


def test_admission_timeout_rejects_and_cleans_waiter_count():
    app = _new_app(max_concurrent=1, max_waiting=1, admission_timeout=0.03)
    controller = app.state.inference_admission
    started = threading.Event()
    release = threading.Event()

    def blocking_work(_value):
        started.set()
        release.wait(3)
        return "done"

    _install_services(app, generate=blocking_work, answer=blocking_work)
    rejected_before = _metric_value("ai_platform_inference_rejected_total")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "one"}, headers=_headers())
            )
            await _wait_for_event(started)
            rejected = await client.post(
                "/rag", json={"question": "two"}, headers=_headers()
            )
            assert rejected.status_code == 503
            assert rejected.headers["retry-after"] == "1"
            assert rejected.json()["error"]["code"] == "service_unavailable"
            assert controller.waiting_requests == 0
            assert (
                _metric_value("ai_platform_inference_rejected_total")
                == rejected_before + 1
            )
            release.set()
            return await active_task

    active_response = asyncio.run(scenario())
    assert active_response.status_code == 200


def test_overload_is_counted_as_http_503_not_unhandled_error(monkeypatch):
    controller = InferenceAdmissionController(
        max_concurrent_requests=1,
        max_waiting_requests=0,
        admission_timeout_seconds=1.0,
    )
    monkeypatch.setattr(main_app.state, "inference_admission", controller)
    started = threading.Event()
    release = threading.Event()

    def blocking_generate(_prompt):
        started.set()
        release.wait(3)
        return "done"

    monkeypatch.setitem(
        main_app.dependency_overrides,
        get_llm_service,
        lambda: SimpleNamespace(generate=blocking_generate),
    )
    monkeypatch.setitem(
        main_app.dependency_overrides,
        get_rag_service,
        lambda: SimpleNamespace(answer=lambda _question: "unused"),
    )
    response_labels = {"method": "POST", "path": "/rag", "status": "503"}
    error_labels = {"method": "POST", "path": "/rag"}
    response_before = REGISTRY.get_sample_value(
        "ai_platform_requests_total", response_labels
    ) or 0
    errors_before = REGISTRY.get_sample_value(
        "ai_platform_request_errors_total", error_labels
    ) or 0

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main_app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "hold"}, headers=_headers())
            )
            await _wait_for_event(started)
            rejected = await client.post(
                "/rag", json={"question": "overload"}, headers=_headers()
            )
            release.set()
            active_response = await active_task
            return rejected, active_response

    rejected, active_response = asyncio.run(scenario())

    assert rejected.status_code == 503
    assert active_response.status_code == 200
    assert (
        REGISTRY.get_sample_value("ai_platform_requests_total", response_labels)
        == response_before + 1
    )
    assert (
        REGISTRY.get_sample_value("ai_platform_request_errors_total", error_labels)
        or 0
    ) == errors_before


def test_success_exception_and_downstream_timeout_release_exactly_once():
    app = _new_app(max_concurrent=1, max_waiting=0)
    controller = app.state.inference_admission
    outcomes = iter(("success", RuntimeError("private failure"), TimeoutError("timeout"), "recovered"))

    def generate(_prompt):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _install_services(app, generate=generate, answer=lambda _question: "unused")
    gauge_before = _metric_value("ai_platform_inference_in_flight")
    rejected_before = _metric_value("ai_platform_inference_rejected_total")

    with TestClient(app, raise_server_exceptions=False) as client:
        responses = [
            client.post("/chat", json={"prompt": "test"}, headers=_headers())
            for _ in range(4)
        ]

    assert [response.status_code for response in responses] == [200, 500, 500, 200]
    assert all("private failure" not in response.text for response in responses)
    assert controller.waiting_requests == 0
    assert _metric_value("ai_platform_inference_in_flight") == gauge_before
    assert _metric_value("ai_platform_inference_rejected_total") == rejected_before


def test_cancellation_does_not_release_permit_until_sync_inference_finishes():
    app = _new_app(max_concurrent=1, max_waiting=0)
    controller = app.state.inference_admission
    started = threading.Event()
    finish = threading.Event()

    def blocking_generate(_prompt):
        started.set()
        finish.wait(3)
        return "completed"

    _install_services(
        app,
        generate=blocking_generate,
        answer=lambda _question: "rag response",
    )
    gauge_before = _metric_value("ai_platform_inference_in_flight")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "hold"}, headers=_headers())
            )
            await _wait_for_event(started)
            active_task.cancel()
            await asyncio.sleep(0.03)
            active_task.cancel()
            await asyncio.sleep(0.03)

            assert not active_task.done()
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1
            rejected = await client.post(
                "/rag", json={"question": "must wait"}, headers=_headers()
            )
            assert rejected.status_code == 503
            assert controller.waiting_requests == 0
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1

            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await active_task

            assert _metric_value("ai_platform_inference_in_flight") == gauge_before
            return await client.post(
                "/chat", json={"prompt": "after release"}, headers=_headers()
            )

    recovered = asyncio.run(scenario())
    assert recovered.status_code == 200
    assert controller.waiting_requests == 0


def test_cancelled_waiter_decrements_queue_count_and_does_not_reject():
    app = _new_app(max_concurrent=1, max_waiting=1, admission_timeout=1.0)
    controller = app.state.inference_admission
    started = threading.Event()
    release = threading.Event()

    def blocking_work(_value):
        started.set()
        release.wait(3)
        return "done"

    _install_services(app, generate=blocking_work, answer=blocking_work)
    rejected_before = _metric_value("ai_platform_inference_rejected_total")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "one"}, headers=_headers())
            )
            await _wait_for_event(started)
            cancelled_waiter = asyncio.create_task(
                client.post("/rag", json={"question": "cancel me"}, headers=_headers())
            )
            await _wait_until(lambda: _waiter_count(controller) == 1)
            cancelled_waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled_waiter

            assert controller.waiting_requests == 0
            assert _metric_value("ai_platform_inference_rejected_total") == rejected_before

            next_waiter = asyncio.create_task(
                client.post("/rag", json={"question": "wait"}, headers=_headers())
            )
            await _wait_until(lambda: _waiter_count(controller) == 1)
            release.set()
            return await asyncio.gather(active_task, next_waiter)

    responses = asyncio.run(scenario())
    assert [response.status_code for response in responses] == [200, 200]
    assert controller.waiting_requests == 0


def test_auth_validation_and_non_inference_endpoints_do_not_use_capacity(monkeypatch):
    app = _new_app(max_concurrent=1, max_waiting=0)
    controller = app.state.inference_admission
    started = threading.Event()
    release = threading.Event()

    def blocking_generate(_prompt):
        started.set()
        release.wait(3)
        return "done"

    _install_services(
        app,
        generate=blocking_generate,
        answer=lambda _question: "rag response",
    )
    gauge_before = _metric_value("ai_platform_inference_in_flight")
    rejected_before = _metric_value("ai_platform_inference_rejected_total")

    async def healthy_dependencies():
        return {"litellm": True, "qdrant": True}

    monkeypatch.setattr(routes, "check_dependencies", healthy_dependencies)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver",
        ) as client:
            active_task = asyncio.create_task(
                client.post("/chat", json={"prompt": "hold"}, headers=_headers())
            )
            await _wait_for_event(started)
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1

            unauthorized = await client.post("/chat", json={"prompt": "x"})
            invalid = await client.post(
                "/rag",
                json={"question": {"private": "invalid"}},
                headers=_headers(),
            )
            root = await client.get("/", headers=_headers())
            health = await client.get("/health")
            ready = await client.get("/ready")
            metrics = await client.get("/metrics")

            assert unauthorized.status_code == 401
            assert invalid.status_code == 422
            assert root.status_code == health.status_code == ready.status_code == 200
            assert metrics.status_code == 200
            assert controller.waiting_requests == 0
            assert _metric_value("ai_platform_inference_in_flight") == gauge_before + 1
            assert _metric_value("ai_platform_inference_rejected_total") == rejected_before
            release.set()
            return await active_task

    active_response = asyncio.run(scenario())
    assert active_response.status_code == 200
    assert _metric_value("ai_platform_inference_in_flight") == gauge_before


@pytest.mark.parametrize("application", APPLICATIONS)
def test_both_app_factories_attach_and_use_an_application_scoped_controller(
    application, monkeypatch
):
    assert isinstance(
        application.state.inference_admission,
        InferenceAdmissionController,
    )
    monkeypatch.setitem(
        application.dependency_overrides,
        get_llm_service,
        lambda: SimpleNamespace(generate=lambda _prompt: "chat response"),
    )
    monkeypatch.setitem(
        application.dependency_overrides,
        get_rag_service,
        lambda: SimpleNamespace(answer=lambda _question: "rag response"),
    )

    with TestClient(application) as client:
        chat = client.post("/chat", json={"prompt": "test"}, headers=_headers())
        rag = client.post("/rag", json={"question": "test"}, headers=_headers())

    assert chat.status_code == rag.status_code == 200
