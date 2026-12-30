from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts


from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user
from app.core.config import settings
from app.db.session import get_db
from app.schemas.logsbee import LogsbeeUserContext
from app.models.user_preferences import UserPreferences
from app.models.user_settings import UserSettings

router = APIRouter(prefix="/preferences", tags=["User preferences"])


class PreferencesUpdate(BaseModel):
    transcription_language: str | None = Field(
        default=None,
        min_length=2,
        max_length=12,
        pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]+)?$",
    )
    default_language: str | None = Field(
        default=None,
        min_length=2,
        max_length=12,
        pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]+)?$",
    )
    automatic_backup_enabled: bool | None = None
    jurisdiction_country: str | None = Field(
        default=None,
        min_length=2,
        max_length=2,
        pattern=r"^[A-Z]{2}$",
    )


def _get_or_create(db: Session, user_id):
    settings_row = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
    if settings_row is None:
        legacy = db.query(UserPreferences).filter(UserPreferences.user_id == user_id).first()
        settings_row = UserSettings(
            user_id=user_id,
            default_language=legacy.transcription_language if legacy else "en",
            automatic_backup_enabled=True,
            jurisdiction_country="IN",
        )
        db.add(settings_row)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            # Another first read can initialize this user's settings concurrently.
            if getattr(exc.orig, "sqlstate", None) != "23505":
                raise
            existing = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
            if existing is None:
                raise
            return existing
        db.refresh(settings_row)
    return settings_row


def _serialize(row: UserSettings):
    return {
        "default_language": row.default_language,
        "transcription_language": row.default_language,
        "automatic_backup_enabled": row.automatic_backup_enabled,
        "jurisdiction_country": row.jurisdiction_country or "IN",
        "transcription_provider": settings.transcription_provider.strip().lower(),
    }


@router.get(
    "/",
    responses=api_responses(401, 403, 422, 500, 502, 503, success=contracts.Preferences),
)
def get_preferences(
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    row = _get_or_create(db, user.id)
    return _serialize(row)


@router.put(
    "/",
    responses=api_responses(401, 403, 422, 500, 502, 503, success=contracts.Preferences),
)
def update_preferences(
    payload: PreferencesUpdate,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    row = _get_or_create(db, user.id)
    language = payload.default_language or payload.transcription_language
    if language:
        row.default_language = language
    if payload.automatic_backup_enabled is not None:
        row.automatic_backup_enabled = payload.automatic_backup_enabled
    if payload.jurisdiction_country is not None:
        row.jurisdiction_country = payload.jurisdiction_country
    db.commit()
    db.refresh(row)
    return _serialize(row)

