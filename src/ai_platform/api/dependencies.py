"""
FastAPI dependency providers.
"""

from functools import lru_cache
from typing import Callable

from fastapi import Request

from ai_platform.embeddings import EmbeddingClient
from ai_platform.llm import LLMService
from ai_platform.rag import (
    ContextBuilder,
    RAGService,
)
from ai_platform.retrieval.service import RetrievalService
from ai_platform.vector_store import VectorStore


@lru_cache()
def get_embedding_client() -> EmbeddingClient:
    return EmbeddingClient()


@lru_cache()
def get_vector_store() -> VectorStore:
    return VectorStore()


@lru_cache()
def get_retrieval_service() -> RetrievalService:

    return RetrievalService(
        embedding_client=get_embedding_client(),
        vector_store=get_vector_store(),
    )


@lru_cache()
def get_llm_service() -> LLMService:

    return LLMService()


@lru_cache()
def get_rag_service() -> RAGService:

    return RAGService(
        retrieval_service=get_retrieval_service(),
        context_builder=ContextBuilder(),
        llm_service=get_llm_service(),
    )


async def get_llm_service_factory(request: Request) -> Callable[[], LLMService]:
    """Return the configured provider without constructing the service yet."""
    return request.app.dependency_overrides.get(get_llm_service, get_llm_service)


async def get_rag_service_factory(request: Request) -> Callable[[], RAGService]:
    """Return the configured provider without constructing the service yet."""
    return request.app.dependency_overrides.get(get_rag_service, get_rag_service)
