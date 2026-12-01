"""
Observability middleware.
"""

import logging
import time

from fastapi import Request

from ai_platform.observability.metrics import REQUEST_COUNT
from ai_platform.observability.metrics import REQUEST_DURATION
from ai_platform.observability.metrics import REQUEST_ERRORS
from ai_platform.observability.request_path import normalized_route_path

logger = logging.getLogger("ai_platform")


async def observability_middleware(
    request: Request,
    call_next,
):
    """
    Record request metrics and structured logs.
    """

    start = time.perf_counter()
    try:
        response = await call_next(request)

    except Exception:
        path = normalized_route_path(request.scope)
        REQUEST_ERRORS.labels(
            method=request.method,
            path=path,
        ).inc()

        raise

    path = normalized_route_path(request.scope)
    duration = time.perf_counter() - start

    REQUEST_COUNT.labels(
        method=request.method,
        path=path,
        status=response.status_code,
    ).inc()

    REQUEST_DURATION.labels(
        method=request.method,
        path=path,
    ).observe(duration)

    logger.info(
        "Request completed",
        extra={
            "request_id": request.state.request_id,
            "method": request.method,
            "path": path,
            "status_code": response.status_code,
            "duration_ms": round(duration * 1000, 2),
        },
    )

    return response
