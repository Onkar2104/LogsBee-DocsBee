from app.core.performance import PerformanceMiddleware
from app.integrations.logsbee.client import logsbee_client
from app.services.google_drive_service import GoogleDriveService
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from app.core.api_errors import RequestIdMiddleware, install_api_errors
from app.api.openapi_responses import api_responses
from app.schemas.response_contracts import RootResponse
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.internal_jobs import router as internal_jobs_router
from app.api.routes.employee_workload import router as employee_workload_router
from app.api.routes.payments import router as payments_router
from app.api.routes.legal_templates import router as legal_templates_router
from app.api.routes.cases import router as cases_router
from app.api.routes.client_files import router as client_files_router
from app.api.routes.clients import router as clients_router
from app.api.routes.health import router as health_router
from app.api.routes.me import router as me_router
from app.api.routes.documents import router as documents_router
from app.api.routes.transcriptions import router as transcriptions_router
from app.api.routes.google_drive import router as google_drive_router
from app.api.routes.preferences import router as preferences_router
from app.models.document import Document, DocumentShare
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording, GoogleDriveConnection, GoogleOAuthState
from app.models.user_preferences import UserPreferences
from app.models.user_settings import UserSettings
from app.core.config import settings
from app.core.external_email_client import close_external_email_client, start_email_delivery


logger = logging.getLogger(__name__)
_trash_purge_task = None


async def _purge_expired_trash_periodically():
    from app.db.session import SessionLocal
    from app.services.document_service import DocumentService

    while True:
        db = SessionLocal()
        try:
            result = DocumentService.purge_expired_trash(db)
            if any(result.values()):
                logger.info("Expired DocsBee Trash items permanently deleted: %s", result)
        except Exception:
            db.rollback()
            logger.exception("Scheduled DocsBee Trash cleanup failed")
        finally:
            db.close()
        await asyncio.sleep(3600)


async def start_trash_cleanup():
    global _trash_purge_task
    # External CRON owns scheduled cleanup; do not run a competing startup loop.
    _trash_purge_task = None


async def stop_trash_cleanup():
    global _trash_purge_task
    if _trash_purge_task:
        _trash_purge_task.cancel()
        try:
            await _trash_purge_task
        except asyncio.CancelledError:
            pass
        _trash_purge_task = None



@asynccontextmanager
async def application_lifespan(_application: FastAPI):
    await start_trash_cleanup()
    try:
        start_email_delivery()
        yield
    finally:
        try:
            await stop_trash_cleanup()
        finally:
            try:
                logsbee_client.close()
            finally:
                try:
                    GoogleDriveService.close_http_client()
                finally:
                    close_external_email_client()



app = FastAPI(
    title=settings.app_name, debug=settings.debug, version="0.1.0", lifespan=application_lifespan
)
install_api_errors(app)
app.add_middleware(PerformanceMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Server-Timing", "X-Request-ID", "Retry-After"],
)
app.add_middleware(RequestIdMiddleware)

app.include_router(internal_jobs_router, prefix=settings.api_v1_prefix)
app.include_router(employee_workload_router, prefix=settings.api_v1_prefix)
app.include_router(payments_router, prefix=settings.api_v1_prefix)
app.include_router(legal_templates_router, prefix=settings.api_v1_prefix)
app.include_router(cases_router, prefix=settings.api_v1_prefix)
app.include_router(client_files_router, prefix=settings.api_v1_prefix)
app.include_router(clients_router, prefix=settings.api_v1_prefix)
app.include_router(health_router, prefix=settings.api_v1_prefix)
app.include_router(me_router, prefix=settings.api_v1_prefix)
app.include_router(documents_router, prefix=settings.api_v1_prefix)
app.include_router(transcriptions_router, prefix=settings.api_v1_prefix)
app.include_router(google_drive_router, prefix=settings.api_v1_prefix)
app.include_router(preferences_router, prefix=settings.api_v1_prefix)


@app.get("/", tags=["Root"], response_model=RootResponse, responses=api_responses(500))
def root() -> dict[str, str]:
    return {"message": "Welcome to DocsBee API", "docs": "/docs"}
