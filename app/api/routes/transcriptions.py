from app.api.openapi_responses import api_responses
from app.schemas.audio import validate_audio
from app.core.api_errors import FieldValidationError
from app.schemas import response_contracts as contracts

import logging

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user
from app.db.session import get_db
from app.schemas.logsbee import LogsbeeUserContext
from app.services.transcription_service import TranscriptionService


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/transcriptions", tags=["Transcription"])
MAX_AUDIO_SIZE = 25 * 1024 * 1024
ALLOWED_AUDIO_TYPES = {
    "audio/webm", "audio/ogg", "audio/wav", "audio/x-wav", "audio/mpeg",
    "audio/mp4", "audio/aac", "audio/flac", "video/webm", "application/octet-stream",
}


@router.post(
    "/",
    status_code=status.HTTP_200_OK,
    responses=api_responses(
        400, 401, 403, 413, 415, 422, 500, 502, 503,
        success=contracts.Transcription,
    ),
)
def transcribe_audio(
    file: UploadFile = File(...),
    language: str | None = Query(default=None, min_length=2, max_length=10),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    media_type = (file.content_type or "").split(";")[0].strip().lower()
    if media_type and media_type not in ALLOWED_AUDIO_TYPES:
        raise FieldValidationError(["body", "file"], "audio_format", status=415)
    audio_bytes = file.file.read(MAX_AUDIO_SIZE + 1)
    if not audio_bytes:
        raise FieldValidationError(["body", "file"], "audio_empty", status=400)
    if len(audio_bytes) > MAX_AUDIO_SIZE:
        raise FieldValidationError(["body", "file"], "audio_size", status=413)

    validate_audio(audio_bytes, media_type, language)
    filename = file.filename or "recording.webm"
    try:
        result = TranscriptionService.transcribe(audio_bytes, filename, language)
    except ValueError as exc:
        raise FieldValidationError(["body", "file"], "audio_provider", status=400) from exc
    except Exception as exc:
        logger.warning("Audio transcription failed: %s", type(exc).__name__)
        raise FieldValidationError(["body", "file"], "audio_processing") from exc

    return result
