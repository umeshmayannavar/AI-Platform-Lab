"""
API routes for AI Platform Lab.
"""

from typing import Callable

from fastapi import APIRouter
from fastapi import Depends
from fastapi.responses import JSONResponse

from ai_platform.api.auth import require_api_key
from ai_platform.api.dependencies import (
    get_llm_service_factory,
    get_rag_service_factory,
)
from ai_platform.api.readiness import check_dependencies
from ai_platform.api.workload import InferenceAdmissionController
from ai_platform.api.workload import get_inference_admission
from ai_platform.api.workload import run_admitted_inference

from ai_platform.api.models import (
    ChatRequest,
    ChatResponse,
    RAGRequest,
    RAGResponse,
)

from ai_platform.llm import LLMService
from ai_platform.rag import RAGService


router = APIRouter()


@router.get("/", dependencies=[Depends(require_api_key)])
def root():
    """
    Root endpoint.
    """

    return {
        "name": "AI Platform Lab",
        "version": "0.1.0",
        "status": "running",
    }


@router.get("/health")
def health():
    """
    Liveness probe.
    """

    return {
        "status": "healthy",
    }


@router.get("/ready")
async def ready():
    """
    Readiness probe.
    """

    dependency_checks = await check_dependencies()
    dependencies = {
        name: "ok" if healthy else "unavailable"
        for name, healthy in dependency_checks.items()
    }
    is_ready = all(dependency_checks.values())

    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={
            "status": "ready" if is_ready else "not_ready",
            "dependencies": dependencies,
        },
    )


@router.post(
    "/chat",
    response_model=ChatResponse,
    tags=["Chat"],
    dependencies=[Depends(require_api_key)],
)
async def chat_endpoint(
    request: ChatRequest,
    llm_service_factory: Callable[[], LLMService] = Depends(get_llm_service_factory),
    admission: InferenceAdmissionController = Depends(get_inference_admission),
) -> ChatResponse:
    response = await run_admitted_inference(
        admission,
        lambda: llm_service_factory().generate(request.prompt),
    )

    return ChatResponse(
        response=response,
    )


@router.post(
    "/rag",
    response_model=RAGResponse,
    tags=["RAG"],
    dependencies=[Depends(require_api_key)],
)
async def rag_endpoint(
    request: RAGRequest,
    rag_service_factory: Callable[[], RAGService] = Depends(get_rag_service_factory),
    admission: InferenceAdmissionController = Depends(get_inference_admission),
) -> RAGResponse:
    answer = await run_admitted_inference(
        admission,
        lambda: rag_service_factory().answer(request.question),
    )

    return RAGResponse(
        answer=answer,
    )
