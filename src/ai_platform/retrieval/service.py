"""
Semantic retrieval service.
"""

import time

from ai_platform.config import settings

from ai_platform.embeddings import EmbeddingClient
from ai_platform.vector_store import VectorStore
from ai_platform.metrics import (
    RETRIEVAL_LATENCY,
    RETRIEVAL_DOCUMENT_COUNT,
)


class RetrievalService:
    """
    Retrieves the most relevant document chunks
    for a natural language question.
    """

    def __init__(
        self,
        embedding_client: EmbeddingClient,
        vector_store: VectorStore,
    ):
        self.embedding_client = embedding_client
        self.vector_store = vector_store

    def retrieve(
        self,
        question: str,
        top_k: int | None = None,
    ) -> list[dict]:
        """
        Retrieve the most relevant chunks for a question.

        If ``top_k`` is not provided, the default configured
        retrieval limit from application settings is used.
        """

        start_time = time.time()

        try:
            embedding = self.embedding_client.embed(
                question
            )

            documents = self.vector_store.search(
                embedding,
                limit=top_k or settings.retrieval.top_k,
            )

            RETRIEVAL_DOCUMENT_COUNT.observe(
                len(documents)
            )

            return documents

        finally:
            RETRIEVAL_LATENCY.observe(
                time.time() - start_time
            )