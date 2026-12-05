"""
FastAPI application.
"""

from fastapi import FastAPI
from fastapi.responses import Response

# IMPORTANT:
# Import AI metrics before creating Prometheus endpoint
import ai_platform.metrics  # noqa: F401

from ai_platform.api.routes import router
from ai_platform.api.errors import register_error_handlers
from ai_platform.api.workload import configure_inference_admission
from ai_platform.observability.metrics import metrics_response


def create_app() -> FastAPI:
    """
    Application factory.
    """

    app = FastAPI(
        title="AI Platform Lab",
        description="Production-ready AI Platform built with LiteLLM, Qdrant and FastAPI.",
        version="0.1.0",
    )

    configure_inference_admission(app)
    register_error_handlers(app)
    app.include_router(router)

    @app.get(
        "/metrics",
        tags=["Observability"],
        description="Prometheus metrics endpoint.",
    )
    def metrics():
        content, media_type = metrics_response()

        return Response(
            content=content,
            media_type=media_type,
        )

    return app


app = create_app()
