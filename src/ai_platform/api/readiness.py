"""Dependency probes used by the API readiness endpoint."""

import asyncio

import httpx

from ai_platform.config import settings


REQUEST_TIMEOUT_SECONDS = 1.0
OVERALL_TIMEOUT_SECONDS = 2.0


async def _probe(client: httpx.AsyncClient, url: str) -> bool:
    """Return whether a dependency responds with a successful HTTP status."""

    try:
        response = await client.get(url)
    except (httpx.HTTPError, ValueError):
        return False

    return response.is_success


async def check_dependencies() -> dict[str, bool]:
    """Probe LiteLLM and Qdrant concurrently within a bounded time."""

    litellm_url = f"{settings.litellm.base_url.rstrip('/')}/health/readiness"
    qdrant_url = f"http://{settings.qdrant.host}:{settings.qdrant.port}/readyz"

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS),
        follow_redirects=False,
    ) as client:
        probes = {
            "litellm": asyncio.create_task(_probe(client, litellm_url)),
            "qdrant": asyncio.create_task(_probe(client, qdrant_url)),
        }
        try:
            completed, _ = await asyncio.wait(
                probes.values(),
                timeout=OVERALL_TIMEOUT_SECONDS,
            )

            results = {}
            for name, task in probes.items():
                if task not in completed:
                    results[name] = False
                    continue
                try:
                    results[name] = task.result()
                except Exception:
                    results[name] = False

            return results
        finally:
            tasks = tuple(probes.values())
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
