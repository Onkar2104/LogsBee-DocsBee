"""Best-effort post-response backup; committed fallback rows are the durable queue."""
import logging

from sqlalchemy.orm import Session

log = logging.getLogger(__name__)


def enqueue(db, model, row_id):
    # Only request sessions with an installed dispatcher are eligible.
    if isinstance(db, Session):
        jobs = db.info.get("immediate_content_backup")
        if jobs is not None:
            jobs.add((model, row_id))


def dispatch(jobs):
    from app.db.session import SessionLocal
    from app.models.document import Document
    from app.models.document_format_version import DocumentFormatVersion
    from app.models.legal_template import LegalTemplate, LegalTemplateVersion
    from app.models.user_settings import UserSettings
    from app.services.content_backup_worker import stage
    from app.services.docx_backup_recovery import retry_docx
    from app.services.google_drive_service import GoogleDriveService
    from app.services.template_content_storage import TemplateContentStorage

    for model, row_id in tuple(jobs):
        try:
            with SessionLocal() as db:
                row = db.get(model, row_id)
                if row is None:
                    continue
                if model is Document:
                    owner = row.owner_user_id
                    fields = ("content", "template_values_snapshot")
                elif model is DocumentFormatVersion:
                    parent = db.get(Document, row.document_id)
                    if parent is None or parent.is_deleted:
                        continue
                    owner = parent.owner_user_id
                    fields = ("content_json", "content_html")
                elif model is LegalTemplateVersion:
                    parent = db.get(LegalTemplate, row.template_id)
                    if parent is None or parent.template_scope != "custom":
                        continue
                    owner = row.storage_owner_user_id or parent.created_by
                    fields = TemplateContentStorage.FIELDS
                else:
                    continue
                if not owner:
                    continue
                preference = db.query(UserSettings).filter(UserSettings.user_id == owner).first()
                if preference is not None and not preference.automatic_backup_enabled:
                    continue
                if not GoogleDriveService.connection(db, str(owner)):
                    continue
                if stage(db, model, row_id, owner, fields, verify_readback=True):
                    if model in (Document, DocumentFormatVersion):
                        retry_docx(db, model, row_id, owner)
        except Exception as exc:
            # Scheduled recovery can retry the committed row. Never log content.
            log.warning("Immediate content backup deferred: model=%s error=%s",
                        model.__name__, type(exc).__name__)
