"""Application-scoped admission control for synchronous inference work."""

import asyncio
from contextlib import asynccontextmanager
from math import ceil
from typing import Any, AsyncIterator, Callable

from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Request
from starlette.concurrency import run_in_threadpool

from ai_platform.config import settings
from ai_platform.metrics import INFERENCE_IN_FLIGHT
from ai_platform.metrics import INFERENCE_REJECTED


class InferenceAdmissionController:
    """Bound active and queued inference requests for one application instance."""

    def __init__(
        self,
        *,
        max_concurrent_requests: int,
        max_waiting_requests: int,
        admission_timeout_seconds: float,
    ) -> None:
        self._slots = asyncio.BoundedSemaphore(max_concurrent_requests)
        self._max_waiting_requests = max_waiting_requests
        self._admission_timeout_seconds = admission_timeout_seconds
        self._retry_after_seconds = str(max(1, ceil(admission_timeout_seconds)))
        self._waiting_requests = 0

    @property
    def waiting_requests(self) -> int:
        """Return current queued requests; accessed on the owning event loop."""
        return self._waiting_requests

    def _reject(self) -> None:
        INFERENCE_REJECTED.inc()
        raise HTTPException(
            status_code=503,
            detail="Inference capacity is temporarily unavailable.",
            headers={"Retry-After": self._retry_after_seconds},
        )

    async def _acquire(self) -> None:
        queued = False

        # This state transition has no await point, so requests on this event
        # loop cannot race between checking capacity and reserving a queue slot.
        if self._slots.locked():
            if self._waiting_requests >= self._max_waiting_requests:
                self._reject()
            self._waiting_requests += 1
            queued = True

        try:
            if queued:
                try:
                    await asyncio.wait_for(
                        self._slots.acquire(),
                        timeout=self._admission_timeout_seconds,
                    )
                except TimeoutError:
                    self._reject()
            else:
                await self._slots.acquire()
        finally:
            if queued:
                self._waiting_requests -= 1

        INFERENCE_IN_FLIGHT.inc()

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Acquire a bounded slot and release it exactly once on exit."""
        await self._acquire()
        try:
            yield
        finally:
            self._slots.release()
            INFERENCE_IN_FLIGHT.dec()


def configure_inference_admission(app: FastAPI) -> None:
    """Attach a fresh controller to an application instance."""
    app.state.inference_admission = InferenceAdmissionController(
        max_concurrent_requests=settings.inference.max_concurrent_requests,
        max_waiting_requests=settings.inference.max_waiting_requests,
        admission_timeout_seconds=settings.inference.admission_timeout_seconds,
    )


async def get_inference_admission(request: Request) -> InferenceAdmissionController:
    """Return the controller attached to this application instance."""
    return request.app.state.inference_admission


async def run_admitted_inference(
    controller: InferenceAdmissionController,
    function: Callable[..., Any],
    *args: Any,
) -> Any:
    """Run synchronous AI work under an admission slot in AnyIO's worker pool."""
    async with controller.slot():
        # Starlette delegates to AnyIO with abandon_on_cancel=False by default.
        # Shield the worker task too: a direct cancellation of the ASGI task must
        # not let this context release capacity while the sync function continues.
        worker_task = asyncio.create_task(run_in_threadpool(function, *args))
        try:
            return await asyncio.shield(worker_task)
        except asyncio.CancelledError:
            while not worker_task.done():
                try:
                    await asyncio.shield(worker_task)
                except asyncio.CancelledError:
                    # A repeated disconnect cancellation must not abandon work.
                    continue
                except Exception:
                    break
            try:
                worker_task.result()
            except (Exception, asyncio.CancelledError):
                # The disconnected caller cannot receive the result, but the
                # worker must finish before the admission slot can be released.
                pass
            raise
