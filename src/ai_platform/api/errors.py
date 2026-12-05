"""Safe API error responses and per-request correlation IDs."""

import logging
import re
from uuid import uuid4

from fastapi import FastAPI
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from ai_platform.observability.request_path import normalized_route_path


logger = logging.getLogger("ai_platform.api.errors")

REQUEST_ID_HEADER = b"x-request-id"
SAFE_EXCEPTION_HEADERS = {"www-authenticate", "allow", "retry-after"}
SAFE_VALIDATION_LOCATIONS = {
    "body",
    "query",
    "path",
    "header",
    "cookie",
    "prompt",
    "question",
    "text",
    "top_k",
    "__root__",
}
SAFE_ERROR_CODE = re.compile(r"^[a-z0-9_]{1,64}$")

HTTP_ERROR_MESSAGES = {
    400: ("bad_request", "The request could not be processed."),
    401: ("authentication_failed", "Authentication failed."),
    403: ("forbidden", "Access is denied."),
    404: ("not_found", "Resource not found."),
    405: ("method_not_allowed", "Method not allowed."),
    422: ("validation_error", "Request validation failed."),
    503: ("service_unavailable", "Service is temporarily unavailable."),
    500: ("internal_error", "An unexpected error occurred."),
}


def _request_id(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if not request_id:
        request_id = uuid4().hex
        request.state.request_id = request_id
    return request_id


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, object]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    request_id = _request_id(request)
    error = {
        "code": code,
        "message": message,
        "request_id": request_id,
    }
    if details is not None:
        error["details"] = details

    safe_headers = dict(headers or {})
    safe_headers["X-Request-ID"] = request_id
    return JSONResponse(
        status_code=status_code,
        content={"error": error},
        headers=safe_headers,
    )


def _safe_validation_location(location: object) -> list[str | int]:
    if not isinstance(location, (tuple, list)):
        return []

    safe_location: list[str | int] = []
    for part in location:
        if isinstance(part, int) and part >= 0:
            safe_location.append(part)
        elif isinstance(part, str) and part in SAFE_VALIDATION_LOCATIONS:
            safe_location.append(part)
        else:
            # Do not echo arbitrary mapping keys or other input-derived values.
            break
    return safe_location


def _safe_validation_code(value: object) -> str:
    if isinstance(value, str) and SAFE_ERROR_CODE.fullmatch(value):
        return value
    return "invalid_value"


async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    code, message = HTTP_ERROR_MESSAGES.get(
        exc.status_code,
        ("http_error", "The request could not be processed."),
    )

    headers = {
        name: value
        for name, value in (exc.headers or {}).items()
        if name.lower() in SAFE_EXCEPTION_HEADERS
    }
    if exc.status_code == 401 and "www-authenticate" not in {
        name.lower() for name in headers
    }:
        headers["WWW-Authenticate"] = "Bearer"

    return _error_response(
        request,
        status_code=exc.status_code,
        code=code,
        message=message,
        headers=headers,
    )


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    details = [
        {
            "location": _safe_validation_location(error.get("loc", ())),
            "code": _safe_validation_code(error.get("type")),
        }
        for error in exc.errors()
    ]
    return _error_response(
        request,
        status_code=422,
        code="validation_error",
        message="Request validation failed.",
        details=details,
    )


async def unexpected_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    request_id = _request_id(request)
    logger.error(
        "API request failed",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": normalized_route_path(request.scope),
            "status_code": 500,
            "error_code": "internal_error",
            "exception_class": type(exc).__name__,
        },
    )
    return _error_response(
        request,
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def _log_stream_failure(request: Request, exc: Exception, status_code: int) -> None:
    logger.error(
        "API response stream terminated early",
        extra={
            "request_id": _request_id(request),
            "method": request.method,
            "path": normalized_route_path(request.scope),
            "status_code": status_code,
            "error_code": "response_stream_error",
            "exception_class": type(exc).__name__,
        },
    )


class RequestContextMiddleware:
    """Assign a fresh request ID and safely contain unhandled HTTP errors."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        response_started = False
        response_complete = False
        response_status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_started, response_complete, response_status_code
            if message["type"] == "http.response.start":
                response_started = True
                response_status_code = message["status"]
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != REQUEST_ID_HEADER
                ]
                headers.append((REQUEST_ID_HEADER, request_id.encode("ascii")))
                message = {**message, "headers": headers}
            elif (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
            ):
                response_complete = True
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as exc:
            request = Request(scope, receive)
            if response_started:
                _log_stream_failure(request, exc, response_status_code)
                if not response_complete:
                    await send_with_request_id(
                        {
                            "type": "http.response.body",
                            "body": b"",
                            "more_body": False,
                        }
                    )
                return
            response = await unexpected_exception_handler(request, exc)
            await response(scope, receive, send_with_request_id)


def register_error_handlers(app: FastAPI) -> None:
    """Install consistent exception handlers and request correlation once."""
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, unexpected_exception_handler)
    app.add_middleware(RequestContextMiddleware)
