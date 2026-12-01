"""Safe API error responses and request correlation tests."""

import asyncio
import json
import logging
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from starlette.requests import Request

from ai_platform.api.app import create_app
from ai_platform.api.dependencies import get_llm_service
from ai_platform.api.dependencies import get_rag_service
from ai_platform.config import settings
from ai_platform.api.errors import RequestContextMiddleware
from ai_platform.api.errors import unexpected_exception_handler
from src.main import app as main_app


APPLICATIONS = [
    pytest.param(main_app, id="main-entry-point"),
    pytest.param(create_app(), id="app-factory"),
]


@pytest.fixture(params=APPLICATIONS)
def app_client(request):
    application = request.param
    with TestClient(application, raise_server_exceptions=False) as client:
        yield application, client


def _request_id(response) -> str:
    request_id = response.headers["x-request-id"]
    assert UUID(request_id).hex == request_id
    assert response.json()["error"]["request_id"] == request_id
    return request_id


def _assert_error(response, status_code: int, code: str, message: str) -> str:
    assert response.status_code == status_code
    body = response.json()
    assert body["error"]["code"] == code
    assert body["error"]["message"] == message
    return _request_id(response)


def _metric_paths() -> set[str]:
    return {
        sample.labels["path"]
        for family in REGISTRY.collect()
        for sample in family.samples
        if "path" in sample.labels
        and sample.name
        in {
            "ai_platform_requests_total",
            "ai_platform_request_errors_total",
            "ai_platform_request_duration_seconds",
        }
    }


def test_http_400_is_safe_and_preserves_allowlisted_headers(app_client):
    application, client = app_client
    original_routes = list(application.router.routes)
    sensitive_detail = "PRIVATE_EXCEPTION_DETAIL"
    sensitive_header = "PRIVATE_HEADER_VALUE"

    def bad_request():
        raise HTTPException(
            status_code=400,
            detail=sensitive_detail,
            headers={
                "Retry-After": "5",
                "X-Private-Diagnostic": sensitive_header,
            },
        )

    application.add_api_route(
        "/__test_error_400",
        bad_request,
        methods=["GET"],
        include_in_schema=False,
    )
    try:
        response = client.get("/__test_error_400")
    finally:
        application.router.routes[:] = original_routes

    _assert_error(response, 400, "bad_request", "The request could not be processed.")
    assert response.headers["retry-after"] == "5"
    assert "x-private-diagnostic" not in response.headers
    assert sensitive_detail not in response.text
    assert sensitive_header not in response.text


def test_successful_responses_have_fresh_server_generated_request_ids(app_client):
    _application, client = app_client
    client_supplied_id = "untrusted-client-request-id"

    first = client.get("/health", headers={"X-Request-ID": client_supplied_id})
    second = client.get("/health", headers={"X-Request-ID": client_supplied_id})

    first_id = first.headers["x-request-id"]
    second_id = second.headers["x-request-id"]
    assert UUID(first_id).hex == first_id
    assert UUID(second_id).hex == second_id
    assert first_id != second_id
    assert first_id != client_supplied_id
    assert second_id != client_supplied_id


@pytest.mark.parametrize(
    ("method", "path", "status_code", "code", "message"),
    [
        ("GET", "/__missing_route", 404, "not_found", "Resource not found."),
        ("POST", "/health", 405, "method_not_allowed", "Method not allowed."),
    ],
)
def test_not_found_and_method_not_allowed_use_standard_errors(
    app_client, method, path, status_code, code, message
):
    _application, client = app_client

    response = client.request(method, path)

    _assert_error(response, status_code, code, message)
    if status_code == 405:
        assert "GET" in response.headers["allow"]


def test_distinct_unmatched_paths_share_bounded_metric_label_and_safe_log(
    caplog,
):
    paths = ["/__unknown_private_a", "/__unknown_private_b"]
    labels = {"method": "GET", "path": "unmatched", "status": "404"}
    before = REGISTRY.get_sample_value("ai_platform_requests_total", labels) or 0
    caplog.set_level(logging.INFO)

    with TestClient(main_app, raise_server_exceptions=False) as client:
        responses = [client.get(path) for path in paths]

    for response in responses:
        _assert_error(response, 404, "not_found", "Resource not found.")
    assert REGISTRY.get_sample_value("ai_platform_requests_total", labels) == before + 2
    metric_paths = _metric_paths()
    assert "unmatched" in metric_paths
    assert all(path not in metric_paths for path in paths)

    request_logs = [
        record for record in caplog.records
        if record.name == "ai_platform" and record.getMessage() == "Request completed"
    ]
    unmatched_logs = [record for record in request_logs if record.path == "unmatched"]
    assert len(unmatched_logs) >= 2
    for path in paths:
        assert all(path not in str(record.__dict__) for record in request_logs)


def test_unmatched_unexpected_error_log_uses_constant_path(caplog):
    private_path = "/__unmatched_private_value"
    scope = {
        "type": "http",
        "method": "GET",
        "path": private_path,
        "query_string": b"token=PRIVATE_QUERY_VALUE",
        "headers": [],
        "app": SimpleNamespace(router=SimpleNamespace(routes=[])),
        "state": {"request_id": "test-request-id"},
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    caplog.set_level(logging.ERROR)
    response = asyncio.run(
        unexpected_exception_handler(Request(scope, receive), RuntimeError("private"))
    )

    assert response.status_code == 500
    assert json.loads(response.body)["error"]["code"] == "internal_error"
    record = next(
        record for record in caplog.records
        if record.getMessage() == "API request failed"
    )
    assert record.path == "unmatched"
    assert private_path not in str(record.__dict__)
    assert "PRIVATE_QUERY_VALUE" not in str(record.__dict__)


def test_parameterized_route_uses_template_in_metrics_and_logs(caplog):
    path_template = "/__test_items/{item_id}"
    private_item = "PRIVATE_ITEM_94821"
    method = "GET"
    labels = {"method": method, "path": path_template}
    before = REGISTRY.get_sample_value("ai_platform_request_errors_total", labels) or 0
    original_routes = list(main_app.router.routes)

    def fail_for_item(item_id: str):
        raise RuntimeError(f"private item {item_id}")

    main_app.add_api_route(
        path_template,
        fail_for_item,
        methods=[method],
        include_in_schema=False,
    )
    caplog.set_level(logging.INFO)
    try:
        with TestClient(main_app, raise_server_exceptions=False) as client:
            response = client.get(f"/__test_items/{private_item}")
    finally:
        main_app.router.routes[:] = original_routes

    _assert_error(response, 500, "internal_error", "An unexpected error occurred.")
    assert private_item not in response.text
    assert REGISTRY.get_sample_value("ai_platform_request_errors_total", labels) == before + 1
    assert private_item not in _metric_paths()
    app_records = [
        record for record in caplog.records if record.name.startswith("ai_platform")
    ]
    assert any(
        getattr(record, "path", None) == path_template for record in app_records
    )
    assert all(private_item not in str(record.__dict__) for record in app_records)


def test_validation_error_omits_sensitive_input(app_client):
    _application, client = app_client
    canary = "PRIVATE_VALIDATION_INPUT"

    response = client.post(
        "/chat",
        json={"prompt": {"secret": canary}},
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    _assert_error(
        response,
        422,
        "validation_error",
        "Request validation failed.",
    )
    assert response.json()["error"]["details"] == [
        {"location": ["body", "prompt"], "code": "string_type"}
    ]
    assert canary not in response.text


@pytest.mark.parametrize("endpoint", ["chat", "rag"])
def test_service_failures_return_correlated_generic_500_without_leaks(
    app_client, monkeypatch, caplog, endpoint
):
    application, client = app_client
    exception_canary = "PRIVATE_DOWNSTREAM_EXCEPTION"
    prompt_canary = "PRIVATE_REQUEST_BODY"
    query_canary = "PRIVATE_QUERY_PARAMETER"

    def fail(_value):
        raise RuntimeError(exception_canary)

    dependency = get_llm_service if endpoint == "chat" else get_rag_service
    method = "generate" if endpoint == "chat" else "answer"
    monkeypatch.setitem(
        application.dependency_overrides,
        dependency,
        lambda: SimpleNamespace(**{method: fail}),
    )
    request_path = "/chat" if endpoint == "chat" else "/rag"
    payload = {"prompt": prompt_canary} if endpoint == "chat" else {
        "question": prompt_canary
    }
    caplog.set_level(logging.INFO)

    response = client.post(
        f"{request_path}?token={query_canary}",
        json=payload,
        headers={
            "Authorization": f"Bearer {settings.api_auth_key}",
            "X-Request-ID": "untrusted-client-request-id",
        },
    )

    request_id = _assert_error(
        response,
        500,
        "internal_error",
        "An unexpected error occurred.",
    )
    assert response.headers["x-request-id"] != "untrusted-client-request-id"
    for canary in (exception_canary, prompt_canary, settings.api_auth_key):
        assert canary not in response.text

    records = [
        record
        for record in caplog.records
        if record.name == "ai_platform.api.errors"
        and record.getMessage() == "API request failed"
    ]
    assert any(
        getattr(record, "request_id", None) == request_id
        and getattr(record, "method", None) == "POST"
        and getattr(record, "path", None) == request_path
        and getattr(record, "status_code", None) == 500
        and getattr(record, "exception_class", None) == "RuntimeError"
        for record in records
    )
    application_log_text = " ".join(
        " ".join(
            str(getattr(record, field, ""))
            for field in (
                "request_id",
                "method",
                "path",
                "status_code",
                "error_code",
                "exception_class",
            )
        )
        for record in caplog.records
        if record.name.startswith("ai_platform")
    )
    for canary in (
        exception_canary,
        prompt_canary,
        query_canary,
        settings.api_auth_key,
    ):
        assert canary not in application_log_text
    assert "Traceback" not in application_log_text


def test_dependency_construction_failure_uses_safe_500(app_client, monkeypatch):
    application, client = app_client
    canary = "PRIVATE_DEPENDENCY_CONSTRUCTION_DETAIL"

    def fail_to_construct_service():
        raise RuntimeError(canary)

    monkeypatch.setitem(
        application.dependency_overrides,
        get_llm_service,
        fail_to_construct_service,
    )

    response = client.post(
        "/chat",
        json={"prompt": "test"},
        headers={"Authorization": f"Bearer {settings.api_auth_key}"},
    )

    _assert_error(
        response,
        500,
        "internal_error",
        "An unexpected error occurred.",
    )
    assert canary not in response.text


def test_unhandled_error_metrics_are_incremented_once_without_response_count(
    monkeypatch,
):
    path = "/chat"
    method = "POST"
    labels = {"method": method, "path": path}

    def counter_value(name, sample_labels):
        return REGISTRY.get_sample_value(name, sample_labels) or 0

    errors_before = counter_value("ai_platform_request_errors_total", labels)
    responses_before = counter_value(
        "ai_platform_requests_total",
        {**labels, "status": "500"},
    )

    def fail_generation(_prompt):
        raise RuntimeError("failure")

    monkeypatch.setitem(
        main_app.dependency_overrides,
        get_llm_service,
        lambda: SimpleNamespace(generate=fail_generation),
    )

    with TestClient(main_app, raise_server_exceptions=False) as client:
        response = client.post(
            path,
            json={"prompt": "test"},
            headers={"Authorization": f"Bearer {settings.api_auth_key}"},
        )

    assert response.status_code == 500
    assert counter_value("ai_platform_request_errors_total", labels) == errors_before + 1
    assert (
        counter_value(
            "ai_platform_requests_total",
            {**labels, "status": "500"},
        )
        == responses_before
    )


def test_handled_http_error_updates_response_metrics_only_once():
    path = "/__test_metrics_400"
    method = "GET"
    response_labels = {"method": method, "path": path, "status": "400"}
    error_labels = {"method": method, "path": path}
    responses_before = (
        REGISTRY.get_sample_value("ai_platform_requests_total", response_labels) or 0
    )
    errors_before = (
        REGISTRY.get_sample_value("ai_platform_request_errors_total", error_labels)
        or 0
    )
    original_routes = list(main_app.router.routes)

    def bad_request():
        raise HTTPException(status_code=400, detail="test-only detail")

    main_app.add_api_route(path, bad_request, methods=[method], include_in_schema=False)
    try:
        with TestClient(main_app, raise_server_exceptions=False) as client:
            response = client.get(path)
    finally:
        main_app.router.routes[:] = original_routes

    assert response.status_code == 400
    assert (
        REGISTRY.get_sample_value("ai_platform_requests_total", response_labels)
        == responses_before + 1
    )
    assert (
        REGISTRY.get_sample_value("ai_platform_request_errors_total", error_labels)
        or 0
    ) == errors_before


def test_exception_after_response_start_is_logged_and_stream_is_terminated(caplog):
    request_id = "server-generated-test-id"
    exception_canary = "PRIVATE_STREAM_EXCEPTION"
    sent_messages = []

    async def broken_stream(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send(
            {"type": "http.response.body", "body": b"partial", "more_body": True}
        )
        raise RuntimeError(exception_canary)

    middleware = RequestContextMiddleware(broken_stream)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/__private_stream_path",
        "raw_path": b"/__private_stream_path",
        "query_string": b"token=PRIVATE_QUERY",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "root_path": "",
        "route": SimpleNamespace(path="/__stream/{stream_id}"),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent_messages.append(message)

    async def run():
        await middleware(scope, receive, send)

    caplog.set_level(logging.ERROR)
    asyncio.run(run())

    starts = [message for message in sent_messages if message["type"] == "http.response.start"]
    bodies = [message for message in sent_messages if message["type"] == "http.response.body"]
    assert len(starts) == 1
    assert starts[0]["status"] == 200
    assert any(message["body"] == b"partial" for message in bodies)
    assert bodies[-1]["body"] == b"" and bodies[-1]["more_body"] is False
    assert (b"x-request-id", scope["state"]["request_id"].encode()) in starts[0]["headers"]
    stream_logs = [
        record for record in caplog.records
        if record.getMessage() == "API response stream terminated early"
    ]
    assert len(stream_logs) == 1
    record = stream_logs[0]
    assert record.request_id == scope["state"]["request_id"]
    assert record.path == "/__stream/{stream_id}"
    assert record.exception_class == "RuntimeError"
    assert exception_canary not in str(record.__dict__)
    assert "/__private_stream_path" not in str(record.__dict__)
    assert "PRIVATE_QUERY" not in str(record.__dict__)
