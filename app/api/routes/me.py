from app.api.openapi_responses import api_responses

from fastapi import APIRouter, Depends

from app.api.dependencies.current_user import get_current_user
from app.schemas.logsbee import LogsbeeUserContext

router = APIRouter(tags=["Authentication"])


@router.get(
    "/me",
    response_model=LogsbeeUserContext,
    summary="Get authenticated user",
    responses=api_responses(401, 403, 422, 500, 502, 503),
)
def read_current_user(
    current_user: LogsbeeUserContext = Depends(get_current_user),
) -> LogsbeeUserContext:
    return current_user
