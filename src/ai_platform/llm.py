"""
LLM service abstraction.

All application code should use LLMService instead of
calling LiteLLM directly.
"""

import time

from openai import OpenAI

from ai_platform.config import settings
from ai_platform.metrics import (
    LLM_REQUEST_COUNT,
    LLM_REQUEST_ERRORS,
    LLM_REQUEST_LATENCY,
    LLM_TOKEN_COUNT,
)


class LLMService:
    """
    Service responsible for LLM interactions.

    Currently backed by LiteLLM using the OpenAI-compatible API.
    """

    def __init__(self):
        self.client = OpenAI(
            base_url=f"{settings.litellm.base_url}/",
            api_key=settings.litellm.api_key,
        )

    def generate(
        self,
        prompt: str,
        model: str | None = None,
    ) -> str:
        """
        Generate a response from the configured LLM.
        """

        start_time = time.time()

        LLM_REQUEST_COUNT.inc()

        try:
            response = self.client.chat.completions.create(
                model=model or settings.models.chat,
                messages=[
                    {
                        "role": "user",
                        "content": prompt,
                    }
                ],
            )

            # Capture token usage if available
            if response.usage:
                LLM_TOKEN_COUNT.inc(
                    response.usage.total_tokens
                )

            return response.choices[0].message.content

        except Exception:
            LLM_REQUEST_ERRORS.inc()
            raise

        finally:
            LLM_REQUEST_LATENCY.observe(
                time.time() - start_time
            )