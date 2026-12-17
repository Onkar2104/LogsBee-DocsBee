from app.api.openapi_responses import api_responses
from app.core.api_errors import ReadinessErrorResponse, error_example
from app.schemas import response_contracts as contracts

from fastapi import APIRouter
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import engine

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    summary="Application liveness",
    response_model=contracts.HealthStatus,
    responses=api_responses(500),
)
def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "voicedocs-api"}


@router.get(
    "/health/ready",
    summary="Application readiness",
    response_model=contracts.ReadyStatus,
    responses=api_responses(
        500, 503,
        extra={503: {
            "model": ReadinessErrorResponse,
            "description": "Database unavailable",
            "headers": {"X-Request-ID": {"schema": {"type": "string", "format": "uuid"}}},
            "content": {"application/json": {"example": error_example(
                503, {"status": "not_ready", "database": "unavailable"}
            )}},
        }},
    ),
)
def readiness_check() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return {"status": "ready", "database": "connected"}
    except SQLAlchemyError:
        # Do not expose database credentials or internal exception details.
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not_ready", "database": "unavailable"},
        )
