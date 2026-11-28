"""
Embedding client backed by LiteLLM.
"""

import time

from openai import OpenAI

from ai_platform.config import settings
from ai_platform.metrics import (
    EMBEDDING_REQUEST_COUNT,
    EMBEDDING_LATENCY,
)


class EmbeddingClient:
    """
    Wrapper around LiteLLM embedding endpoint.
    """

    def __init__(self):

        self.client = OpenAI(
            base_url=f"{settings.litellm.base_url}/",
            api_key=settings.litellm.api_key,
        )

    def embed(
        self,
        text: str,
    ) -> list[float]:

        start_time = time.time()

        EMBEDDING_REQUEST_COUNT.inc()

        try:
            response = self.client.embeddings.create(
                model=settings.models.embedding,
                input=text,
            )

            return response.data[0].embedding

        finally:
            EMBEDDING_LATENCY.observe(
                time.time() - start_time
            )