"""
API routes for AI Platform Lab.
"""

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from ai_platform.api.auth import require_api_key
from ai_platform.api.dependencies import (
    get_llm_service,
    get_rag_service,
)
from ai_platform.api.readiness import check_dependencies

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
def chat_endpoint(
    request: ChatRequest,
    llm_service: LLMService = Depends(get_llm_service),
) -> ChatResponse:

    try:

        response = llm_service.generate(
            request.prompt,
        )

        return ChatResponse(
            response=response,
        )

    except Exception as exc:

        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )


@router.post(
    "/rag",
    response_model=RAGResponse,
    tags=["RAG"],
    dependencies=[Depends(require_api_key)],
)
def rag_endpoint(
    request: RAGRequest,
    rag_service: RAGService = Depends(get_rag_service),
) -> RAGResponse:

    try:

        answer = rag_service.answer(
            request.question,
        )

        return RAGResponse(
            answer=answer,
        )

    except Exception as exc:

        print(f"RAG Error: {exc}")

        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )
