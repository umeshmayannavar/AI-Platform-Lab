"""Reusable API-key authentication for protected application routes."""

from secrets import compare_digest

from fastapi import Depends
from fastapi import HTTPException
from fastapi import status
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.security import HTTPBearer

from ai_platform.config import settings


bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")


def require_api_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    """Require a valid configured Bearer API key without exposing credentials."""
    supplied_key = credentials.credentials if credentials is not None else ""
    expected_key = settings.api_auth_key

    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not compare_digest(
            supplied_key.encode("utf-8"), expected_key.encode("utf-8")
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
