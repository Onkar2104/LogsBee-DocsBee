from app.core.api_errors import CodedHTTPException, ErrorCode
from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts
from fastapi import Response as OpenAPIResponse

import logging
import re
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from fastapi.responses import Response

from app.models.document_format_version import DocumentFormatVersion
from app.models.user_settings import UserSettings
from app.services.document_formatting_service import DocumentFormattingService, sanitize_editor_html
from app.services.google_drive_service import GoogleDriveService

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_access_token, get_current_user
from app.core.performance import measure
from app.db.session import get_db
from app.schemas.document import (
    DocumentCreate, DocumentUpdate, DocumentResponse, DocumentAssociation, DocumentAssociationResponse,
    DocumentShareCreate, DocumentShareResponse, EditRequestDecision,
)
from app.schemas.logsbee import LogsbeeUserContext
from app.services.document_service import DocumentService
from app.services.document_association_service import DocumentAssociationService
from app.services.docx_converter import html_to_docx
from app.services.legal_document_catalog import get_legal_catalog, get_legal_context, validate_document_metadata

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["Documents"])


@router.get(
    "/legal-catalog",
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503, success=contracts.LegalCatalog),
)
def get_document_legal_catalog(user: LogsbeeUserContext = Depends(get_current_user)):
    return get_legal_catalog()


def _require_format_edit_access(db: Session, document, user):
    if DocumentService._can_manage(document, user):
        return
    from app.repositories.document_repository import DocumentRepository
    share = DocumentRepository.get_share(db, document.id, uuid.UUID(user.id))
    if share is None or share.edit_request_status != "approved":
        raise HTTPException(status_code=403, detail="Edit access has not been approved.")


def _lock_document_for_version_write(db: Session, document):
    """Serialize version-number allocation and active-version updates per document."""
    model = type(document)
    locked = db.query(model).filter(model.id == document.id, model.account_id == document.account_id, model.is_deleted.is_(False)).populate_existing().with_for_update().one_or_none()
    if locked is None:
        raise HTTPException(404, "Document not found.")
    return locked


def _stage_version_content(db, document, version):
    from app.services.content_backup_worker import stage
    try:
        return stage(db, DocumentFormatVersion, version.id, document.owner_user_id,
                     ("content_json", "content_html"), verify_readback=True)
    except HTTPException:
        db.rollback()
        return False


@router.post(
    "/{document_id}/export/docx",
    response_class=OpenAPIResponse,
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        binary=('application/vnd.openxmlformats-officedocument.wordprocessingml.document',),
    ),
)
def export_document_docx(
    document_id: uuid.UUID,
    payload: dict,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    """Build a fresh Word-compatible DOCX package from the authorized document HTML."""
    document = DocumentService._get_visible_document(db, document_id, user)
    content_html = payload.get("content_html") if isinstance(payload, dict) else None
    if not isinstance(content_html, str):
        raise HTTPException(status_code=422, detail="Document content must be HTML text.")
    safe_html, _ = sanitize_editor_html(content_html)
    try:
        docx_bytes = html_to_docx(
            safe_html,
            legal_mode=getattr(document, "formatting_mode", "general") == "legal",
        )
    except Exception as exc:
        logger.exception("DOCX export failed (exception_type=%s)", type(exc).__name__)
        raise HTTPException(status_code=500, detail="The Word document could not be generated. Please try again.") from exc

    safe_name = re.sub(r'[<>:"/\\\\|?*]+', "-", document.title).strip(" .") or "DocsBee document"
    filename = f"{safe_name[:120]}.docx"
    from urllib.parse import quote
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"DocsBee-document.docx\"; filename*=UTF-8''{quote(filename)}",
            "Content-Length": str(len(docx_bytes)),
            "Cache-Control": "no-store",
        },
    )


@router.post(
    "/{document_id}/legal-draft-preflight",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.DraftPreflight,
    ),
)
def legal_draft_preflight(
    document_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    """Check for missing legal-draft intake details without generating or saving a version."""
    from app.services.legal_draft_completeness import assess_legal_draft_completeness

    document = DocumentService._get_visible_document(db, document_id, user)
    _require_format_edit_access(db, document, user)
    if document.formatting_mode != "legal":
        raise HTTPException(status_code=422, detail="Legal drafting preflight requires a legal document.")
    try:
        legal_context = get_legal_context(document.jurisdiction, document.legal_category, document.document_type)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="Select a valid legal category and document type first.") from exc
    source = DocumentService._with_content(db, document).content
    if re.search(r"</?(?:p|div|h[1-6]|ul|ol|li|br|strong|b|em|i|u|s|blockquote|a|img|table|thead|tbody|tr|td|th|span)\b", source, re.IGNORECASE):
        source, _images = DocumentFormattingService.prepare_source_with_image_placeholders(source)
    return assess_legal_draft_completeness(source, legal_context)


@router.post(
    "/{document_id}/format",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 429, 500, 502, 503, 504,
        success=contracts.FormatResult,
    ),
)
def format_document(document_id: uuid.UUID, payload: dict | None = None, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    _require_format_edit_access(db, document, user)
    payload = payload if isinstance(payload, dict) else {}
    drafting_mode_value = payload.get("drafting_mode", False)
    if not isinstance(drafting_mode_value, bool):
        raise HTTPException(status_code=422, detail="The drafting_mode option must be true or false.")
    drafting_mode = drafting_mode_value
    document_mode = payload.get("document_mode", "format")
    if document_mode not in {"format", "draft"}:
        raise HTTPException(status_code=422, detail="Choose either AI drafting or formatting-only mode.")
    if drafting_mode and document_mode == "format":
        document_mode = "draft"

    metadata_keys = {"formatting_mode", "jurisdiction", "legal_category", "document_type"}
    template_improvement = document.source_type == "template"
    if template_improvement:
        if drafting_mode or document_mode != "format" or payload.get("legal_draft_details"):
            raise HTTPException(422, "Template documents support formatting-only improvement.")
        if any(key in payload and payload[key] != getattr(document, key) for key in metadata_keys):
            raise HTTPException(409, "Template legal classification is fixed.")
    if metadata_keys.intersection(payload) and not template_improvement:
        candidate = {
            "formatting_mode": payload.get("formatting_mode", document.formatting_mode),
            "jurisdiction": payload.get("jurisdiction", document.jurisdiction),
            "legal_category": payload.get("legal_category", document.legal_category),
            "document_type": payload.get("document_type", document.document_type),
        }
        try:
            normalized = validate_document_metadata(
                candidate["formatting_mode"], candidate["jurisdiction"],
                candidate["legal_category"], candidate["document_type"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if any(normalized[key] != getattr(document, key) for key in metadata_keys):
            raise HTTPException(409, "Save document classification settings before AI formatting.")

    source = DocumentService._with_content(db, document).content
    source_identity = (document.content, document.title, document.formatting_mode, document.jurisdiction, document.legal_category, document.document_type, document.document_language, document.active_format_version_id)
    original_source = source
    images = {}
    if re.search(r"</?(?:p|div|h[1-6]|ul|ol|li|br|strong|b|em|i|u|s|blockquote|a|img|table|thead|tbody|tr|td|th|span)\b", source, re.IGNORECASE):
        source, images = DocumentFormattingService.prepare_source_with_image_placeholders(source)
    legal_context = None
    if document.formatting_mode == "legal":
        try:
            legal_context = get_legal_context(document.jurisdiction, document.legal_category, document.document_type)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="Select a valid India legal category and document type before formatting.") from exc
    if drafting_mode and legal_context is None:
        raise HTTPException(status_code=422, detail="Select a legal document type before using legal drafting mode.")
    legal_draft_details = payload.get("legal_draft_details", {})
    if not isinstance(legal_draft_details, dict):
        raise HTTPException(status_code=422, detail="Legal draft details must be provided as an object.")
    if len(legal_draft_details) > 30:
        raise HTTPException(status_code=422, detail="Too many legal draft details were provided.")
    clean_legal_draft_details = {}
    for field, value in legal_draft_details.items():
        if not isinstance(field, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,79}", field):
            raise HTTPException(status_code=422, detail="A legal draft detail field is invalid.")
        if not isinstance(value, str) or len(value) > 2000:
            raise HTTPException(status_code=422, detail="Each legal draft detail must be text up to 2,000 characters.")
        if value.strip():
            clean_legal_draft_details[field] = value.strip()

    if template_improvement and not DocumentFormattingService.can_apply_template_layout(original_source):
        logger.info("AI formatting rejected before provider call (reason=unsupported_source_structure)")
        raise HTTPException(422, "This document contains a layout that AI improvement cannot safely process yet. Original content retained.")
    else:
        db.rollback()
        structured, html = DocumentFormattingService.format_transcript(
            source,
            legal_context=legal_context,
            drafting_mode=drafting_mode,
            document_mode=document_mode,
            document_title=source_identity[1],
            additional_legal_details=clean_legal_draft_details,
            template_improvement=template_improvement,
        )
    fallback_reason = structured.get("formatting_fallback_reason")
    formatting_fallback = bool(structured.pop("formatting_fallback", False))
    if template_improvement:
        html, renderer_fallback = DocumentFormattingService.render_template_layout(
            original_source, structured, html, images)
        formatting_fallback = formatting_fallback or renderer_fallback
        if formatting_fallback:
            logger.info("Template document formatting used local layout (category=%s)",
                        structured.get("formatting_fallback_reason") or "provider_fallback")
        fallback_reason = structured.get("formatting_fallback_reason") or fallback_reason
        # Store the actual resulting visible content, not an unused AI plan.
        _, visible = sanitize_editor_html(html)
        structured = {"blocks": [{"type": "paragraph", "text": visible}]}
    elif images:
        html = DocumentFormattingService.restore_embedded_images(html, images)
    document = _lock_document_for_version_write(db, document)
    _require_format_edit_access(db, document, user)
    DocumentService._with_content(db, document)
    if source_identity != (document.content, document.title, document.formatting_mode, document.jurisdiction, document.legal_category, document.document_type, document.document_language, document.active_format_version_id):
        raise CodedHTTPException(409, "Document changed during AI processing. Please try again.", code=ErrorCode.DOCUMENT_EDIT_CONFLICT)
    if template_improvement:
        _, before = sanitize_editor_html(original_source)
        _, after = sanitize_editor_html(html)
        if re.sub(r"\s+", " ", before).strip() != re.sub(r"\s+", " ", after).strip():
            raise HTTPException(422, "Improvement changed source wording. Original document retained.")
    if formatting_fallback:
        logger.info("AI formatting rejected safely (reason=%s)", fallback_reason or "unknown")
        if fallback_reason in {"unsupported_source_structure", "nested_unsupported_markup", "source_block_count_mismatch", "complex_source_structure", "source_text_mapping_mismatch", "unsafe_source_markup"}:
            raise HTTPException(422, "AI could not safely improve this document layout. Original content retained. Try simplifying complex layout or retry formatting.")
        raise HTTPException(422, "AI could not produce a safe formatting result. Original content retained. Please retry.")
    return {
        "id": None,
        "content_json": structured,
        "content_html": html,
        "legal_metadata": {
            "formatting_mode": "legal" if legal_context else "general",
            "drafting_mode": drafting_mode,
            "document_mode": document_mode,
            "source": "template_improvement" if template_improvement else "ai_format",
            **(legal_context or {}),
        },
        "backup_status": "unsaved",
    }


@router.post(
    "/{document_id}/versions",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.VersionCreated,
    ),
)
def create_document_version(document_id: uuid.UUID, payload: dict, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    _require_format_edit_access(db, document, user)
    document = _lock_document_for_version_write(db, document)
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Formatted content must be sent as an object.")
    content_html = payload.get("content_html")
    if not isinstance(content_html, str):
        raise HTTPException(status_code=422, detail="Formatted content must be HTML text.")
    try:
        html, plain_text = sanitize_editor_html(content_html)
    except (AttributeError, TypeError) as exc:
        # Keep document text and request bodies out of logs; this traceback records
        # only the failing code path so unexpected sanitizer errors can be diagnosed.
        logger.exception("Formatted-version sanitization failed (exception_type=%s)", type(exc).__name__)
        raise HTTPException(status_code=422, detail="Formatted content could not be validated. Please try again.") from exc
    latest = db.query(DocumentFormatVersion).filter(DocumentFormatVersion.document_id == document.id).order_by(DocumentFormatVersion.version_number.desc()).first()
    version = DocumentFormatVersion(
        document_id=document.id,
        version_number=(latest.version_number + 1) if latest else 1,
        content_json={"blocks": [{"type": "paragraph", "text": plain_text}]},
        content_html=html,
        legal_metadata=(
            {"formatting_mode": "legal", **get_legal_context(document.jurisdiction, document.legal_category, document.document_type)}
            if document.formatting_mode == "legal" else {"formatting_mode": "general"}
        ),
        created_by=uuid.UUID(user.id),
    )
    version.legal_metadata = {**(version.legal_metadata or {}), "source": "manual_save"}
    db.add(version)
    db.flush()
    document.active_format_version_id = version.id
    document.updated_by = uuid.UUID(user.id)
    document.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(version)
    from app.services.immediate_content_backup import enqueue
    enqueue(db, DocumentFormatVersion, version.id)
    return {"id": version.id, "version_number": version.version_number, "content_json": version.content_json, "content_html": version.content_html, "legal_metadata": version.legal_metadata, "backup_status": version.backup_status, "created_at": version.created_at}

@router.put(
    "/{document_id}/versions/{version_id}",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.VersionUpdated,
    ),
)
def replace_document_version(document_id: uuid.UUID, version_id: uuid.UUID, payload: dict, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    _require_format_edit_access(db, document, user)
    document = _lock_document_for_version_write(db, document)
    version = db.query(DocumentFormatVersion).filter(DocumentFormatVersion.id == version_id, DocumentFormatVersion.document_id == document.id, DocumentFormatVersion.is_deleted.is_(False)).first()
    if version is None:
        raise HTTPException(status_code=404, detail="Formatted version not found.")
    if version.content_expired_at is not None:
        raise CodedHTTPException(410, "Formatted version content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
    if (version.legal_metadata or {}).get("source") == "pre_template_refresh":
        raise HTTPException(409, "Preserved content is read-only. Save a new version instead.")
    try:
        html, plain_text = sanitize_editor_html(payload.get("content_html"))
    except (AttributeError, TypeError):
        raise HTTPException(status_code=422, detail="A valid formatted document is required.")
    version.canonical_content_sha256 = None
    if version.fallback_created_at is None:
        version.fallback_created_at = datetime.now(timezone.utc)
    version.content_json = {"blocks": [{"type": "paragraph", "text": plain_text}]}
    version.content_html = html
    version.legal_metadata = (
        {"formatting_mode": "legal", **get_legal_context(document.jurisdiction, document.legal_category, document.document_type)}
        if document.formatting_mode == "legal" else {"formatting_mode": "general"}
    )
    version.legal_metadata = {**(version.legal_metadata or {}), "source": "manual_save"}
    version.updated_at = datetime.now(timezone.utc)
    version.backup_status = "not_backed_up"
    document.active_format_version_id = version.id
    document.updated_by = uuid.UUID(user.id)
    document.updated_at = datetime.now(timezone.utc)

    # Persist the user's edit before making a network request. A Drive outage
    # must never roll back the only saved copy of the formatted document.
    db.commit()
    db.refresh(version)

    from app.services.immediate_content_backup import enqueue
    enqueue(db, DocumentFormatVersion, version.id)
    return {"id": version.id, "version_number": version.version_number, "content_json": version.content_json, "content_html": version.content_html, "legal_metadata": version.legal_metadata, "backup_status": version.backup_status, "created_at": version.created_at, "updated_at": version.updated_at}

@router.post(
    "/{document_id}/versions/{version_id}/backup",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.VersionBackup,
    ),
)
def backup_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    if not DocumentService._can_manage(document, user):
        raise HTTPException(status_code=403, detail="Only the document owner or Account Admin can back up this formatted version.")
    version = db.query(DocumentFormatVersion).filter(DocumentFormatVersion.id == version_id, DocumentFormatVersion.document_id == document.id, DocumentFormatVersion.is_deleted.is_(False)).first()
    if version is None:
        raise HTTPException(status_code=404, detail="Formatted version not found.")
    if version.content_expired_at is not None:
        raise CodedHTTPException(410, "Formatted version content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
    content_html = version.content_html
    if version.fallback_created_at is None and version.canonical_drive_file_id and version.canonical_content_sha256:
        from app.services.drive_content_storage import DriveContentStorage
        payload = DriveContentStorage.download(db, document.owner_user_id,
            version.canonical_drive_file_id, version.canonical_content_sha256)
        if not isinstance(payload, dict) or not isinstance(payload.get("content_html"), str):
            raise HTTPException(502, "Invalid canonical formatted content.")
        content_html = payload["content_html"]
    try:
        if version.drive_file_id:
            remote = GoogleDriveService.update_drive_document(db, str(document.owner_user_id), version.drive_file_id, f"{document.title} - Formatted v{version.version_number}", content_html)
        else:
            remote = GoogleDriveService.upload_formatted_version(db, str(document.owner_user_id), str(document.id), version.version_number, document.title, content_html)
    except HTTPException as exc:
        raise HTTPException(status_code=502, detail="Google Drive is unavailable. The formatted version remains safely stored in DocsBee.") from exc
    version.drive_file_id = remote.get("id")
    version.drive_web_view_link = remote.get("webViewLink") or version.drive_web_view_link
    version.backup_status = "backed_up"
    version.last_backup_at = datetime.now(timezone.utc)
    db.commit()
    if version.backup_status == "backed_up" and not version.canonical_content_sha256:
        _stage_version_content(db, document, version)
    return {"backup_status": version.backup_status, "drive_web_view_link": version.drive_web_view_link}

@router.get(
    "/{document_id}/versions",
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503, success=contracts.VersionList),
)
def list_document_versions(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    versions = db.query(DocumentFormatVersion).filter(
        DocumentFormatVersion.document_id == document.id,
        DocumentFormatVersion.is_deleted.is_(False),
    ).order_by(DocumentFormatVersion.version_number.desc()).all()
    from app.services.content_storage_status import storage_fields
    return {
        "active_version_id": document.active_format_version_id,
        "items": [{
            "id": item.id,
            "version_number": item.version_number,
            **storage_fields(item),
            "version_source": (item.legal_metadata or {}).get("source", "legacy"),
            "backup_status": item.backup_status,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        } for item in versions],
    }


@router.get(
    "/{document_id}/versions/{version_id}",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.VersionDetail,
    ),
)
def get_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    version = db.query(DocumentFormatVersion).filter(
        DocumentFormatVersion.id == version_id,
        DocumentFormatVersion.document_id == document.id,
        DocumentFormatVersion.is_deleted.is_(False),
    ).first()
    if version is None:
        raise HTTPException(status_code=404, detail="Formatted version not found.")
    if version.content_expired_at is not None:
        raise CodedHTTPException(410, "Formatted version content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
    content_json, content_html = version.content_json, version.content_html
    if version.fallback_created_at is None and version.canonical_drive_file_id and version.canonical_content_sha256:
        from app.services.drive_content_storage import DriveContentStorage
        payload = DriveContentStorage.download(
            db, document.owner_user_id, version.canonical_drive_file_id,
            version.canonical_content_sha256,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("content_json"), dict) or not isinstance(payload.get("content_html"), str):
            raise HTTPException(502, "Invalid canonical formatted content.")
        content_json, content_html = payload["content_json"], payload["content_html"]
    from app.services.content_storage_status import storage_fields
    return {
        **storage_fields(version),
        "id": version.id,
        "version_number": version.version_number,
        "content_json": content_json,
        "content_html": content_html,
        "legal_metadata": version.legal_metadata,
        "backup_status": version.backup_status,
        "created_at": version.created_at,
        "updated_at": version.updated_at,
    }


@router.patch(
    "/{document_id}/active-version/{version_id}",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.ActiveVersion,
    ),
)
def set_active_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService._get_visible_document(db, document_id, user)
    _require_format_edit_access(db, document, user)
    version = db.query(DocumentFormatVersion).filter(
        DocumentFormatVersion.id == version_id,
        DocumentFormatVersion.document_id == document.id,
        DocumentFormatVersion.is_deleted.is_(False),
    ).first()
    if version is None:
        raise HTTPException(status_code=404, detail="Formatted version not found.")
    if version.content_expired_at is not None:
        raise CodedHTTPException(410, "Formatted version content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
    document.active_format_version_id = version.id
    document.updated_by = uuid.UUID(user.id)
    document.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"active_version_id": version.id, "version_number": version.version_number}


@router.post(
    "/",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_document(data: DocumentCreate, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return _document_response(db, DocumentService.create(db, data, user), user)


@router.get(
    "/",
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503, success=contracts.DocumentPage),
)
def list_documents(
    scope: str = Query(default="my", pattern="^(my|shared|shared_by_me)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    search: str | None = Query(default=None, max_length=200),
    legal_category: str | None = Query(default=None, max_length=80),
    document_type: str | None = Query(default=None, max_length=100),
    case_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
    token: str = Depends(get_access_token),
):
    return DocumentService.list_for_user(
        db, user, token, scope, page, page_size, search, legal_category, document_type, case_id
    )


@router.get(
    "/unassociated",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.UnassociatedDocument],
    ),
)
def list_unassociated_documents(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
                                search: str = Query("", max_length=200),
                                db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.models.document import Document, DocumentShare
    from sqlalchemy import or_
    account_id = DocumentService._require_account(user)
    user_id = uuid.UUID(user.id)
    q = db.query(Document).filter(Document.account_id == account_id, Document.is_deleted.is_(False),
                                  Document.case_id.is_(None))
    if not DocumentService._is_admin(user):
        q = q.filter(or_(Document.owner_user_id == user_id, db.query(DocumentShare.id).filter(
            DocumentShare.document_id == Document.id, DocumentShare.shared_with_user_id == user_id).exists()))
    if search.strip():
        q = q.filter(Document.title.ilike("%" + search.strip() + "%"))
    total = q.count()
    rows = q.order_by(Document.updated_at.desc(), Document.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    return {"items": [{"id": d.id, "title": d.title, "updated_at": d.updated_at} for d in rows],
            "pagination": {"page": page, "page_size": page_size, "total_records": total,
                           "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size<total, "has_previous": page>1}}


@router.get(
    "/trash",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.DocumentTrashItem],
    ),
)
def list_document_trash(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    return DocumentService.list_trash(db, user, page, page_size)


@router.get(
    "/version-trash",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.AllDeletedVersions,
    ),
)
def list_all_deleted_document_versions(db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.list_all_deleted_versions(db, user)


@router.post(
    "/{document_id}/restore",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.MessageId,
    ),
)
def restore_document(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.restore_document(db, document_id, user)


@router.delete(
    "/{document_id}/permanent",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def permanently_delete_document(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.permanently_delete_document(db, document_id, user)


@router.get(
    "/{document_id}/version-trash",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.DeletedVersions,
    ),
)
def list_deleted_document_versions(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.list_deleted_versions(db, document_id, user)


@router.delete(
    "/{document_id}/versions/{version_id}",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.VersionTrashed,
    ),
)
def delete_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.delete_version(db, document_id, version_id, user)


@router.post(
    "/{document_id}/versions/{version_id}/restore",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.MessageId,
    ),
)
def restore_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.restore_version(db, document_id, version_id, user)


@router.delete(
    "/{document_id}/versions/{version_id}/permanent",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def permanently_delete_document_version(document_id: uuid.UUID, version_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.permanently_delete_version(db, document_id, version_id, user)


@router.get(
    "/sharing-summary",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.SharingSummary,
    ),
)
def get_sharing_summary(db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.get_sharing_summary(db, user)


@router.post(
    "/{document_id}/backup",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.DocumentBackup,
    ),
)
def backup_document(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.backup(db, document_id, user)


@measure("document_serialization")
def _document_response(db: Session, document, user) -> DocumentResponse:
    can_edit = DocumentService._can_manage(document, user)
    if not can_edit:
        from app.repositories.document_repository import DocumentRepository
        share = DocumentRepository.get_share(db, document.id, uuid.UUID(user.id))
        can_edit = bool(share and share.edit_request_status == "approved")
    from app.services.content_storage_status import storage_fields
    response = DocumentResponse.model_validate(document).model_copy(update=storage_fields(document))
    from app.services.case_service import CaseService
    from app.services.client_service import ClientService

    association = DocumentAssociationService.get(db, user, document.id)
    can_manage = DocumentAssociationService.can_manage(document, user)
    metadata = {
        "can_edit": can_edit,
        "can_delete": can_manage and not document.is_primary_case_document,
        "can_manage_association": association["can_manage"],
        "association_hidden": association["association_hidden"],
        "client_id": association["client_id"],
        "case_id": association["case_id"],
    }
    if association["case_id"] is not None:
        case, client = CaseService.get_visible(db, user, association["case_id"])
        metadata["case_title"] = case.case_title
        if document.is_primary_case_document:
            metadata["template_completion_status"] = case.template_completion_status
            if can_manage and not case.is_archived and not client.is_archived:
                try:
                    CaseService.get_visible(db, user, case.id, "cases.update")
                    ClientService.get_visible(db, user, client.id, "clients.view")
                    metadata["can_complete_case"] = case.primary_template_version_id is not None and case.primary_template_version_id == document.template_version_id
                except HTTPException as exc:
                    if exc.status_code not in (403, 404):
                        raise
    return response.model_copy(update=metadata)


@router.get(
    "/{document_id}",
    response_model=DocumentResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def get_document(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService.get(db, document_id, user)
    return _document_response(db, document, user)


@router.put(
    "/{document_id}",
    response_model=DocumentResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def update_document(document_id: uuid.UUID, data: DocumentUpdate, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    document = DocumentService.update(db, document_id, data, user)
    return _document_response(db, document, user)


@router.delete(
    "/{document_id}",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.TrashMessage,
    ),
)
def delete_document(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.delete(db, document_id, user)


@router.post(
    "/{document_id}/shares",
    response_model=DocumentShareResponse,
    status_code=status.HTTP_201_CREATED,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def share_document(document_id: uuid.UUID, data: DocumentShareCreate, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user), token: str = Depends(get_access_token)):
    return DocumentService.share(db, document_id, data.user_id, user, token)


@router.post(
    "/{document_id}/edit-requests",
    response_model=DocumentShareResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def request_edit_access(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.request_edit(db, document_id, user)


@router.patch(
    "/{document_id}/edit-requests/{target_user_id}",
    response_model=DocumentShareResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def decide_edit_access(document_id: uuid.UUID, target_user_id: uuid.UUID, data: EditRequestDecision, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.decide_edit_request(db, document_id, target_user_id, data.decision, user)


@router.get(
    "/{document_id}/shares",
    response_model=list[DocumentShareResponse],
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def list_document_shares(document_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.list_shares(db, document_id, user)


@router.delete(
    "/{document_id}/shares/{target_user_id}",
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503, success=contracts.Message),
)
def revoke_document_share(document_id: uuid.UUID, target_user_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentService.revoke_share(db, document_id, target_user_id, user)

@router.get(
    "/{document_id}/association",
    response_model=DocumentAssociationResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def get_document_association(document_id: uuid.UUID, db: Session = Depends(get_db),
                             user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentAssociationService.get(db, user, document_id)


@router.put(
    "/{document_id}/association",
    response_model=DocumentAssociationResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def set_document_association(document_id: uuid.UUID, data: DocumentAssociation,
                             db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return DocumentAssociationService.set(db, user, document_id, data)
