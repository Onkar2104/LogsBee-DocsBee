from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts

from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import select, func, union_all, literal, cast, String

from app.api.dependencies.current_user import get_current_user
from app.db.session import get_db
from app.schemas.logsbee import LogsbeeUserContext
from app.schemas.legal_template import (
    TemplateCreate, TemplateUpdate, TemplateVersionCreate, TemplateReviewRequest,
    TemplatePreviewRequest, TemplateTranslationRequest, TemplateResponse,
    TemplateVersionResponse, TemplateListResponse, TemplateVersionListResponse,
    TemplateVersionMetadataResponse,
    TemplateSelectionResponse, TemplatePreviewResponse,
    TemplateWorkspaceSave, TemplateWorkspaceResult, TemplateFormatRequest, TemplateFormatResponse,
)
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_template_service import LegalTemplateService as Service
from app.services.legal_template_management import LegalTemplateManagement as Management
from app.services.legal_template_versions import LegalTemplateVersions as Versions
from app.services.legal_template_publication import LegalTemplatePublication as Publication
from app.services.legal_template_preview import LegalTemplatePreview as Preview
from app.services.legal_template_translation import LegalTemplateTranslation as Translation

from app.services.legal_template_workspace_analysis import WorkspaceAnalysis
from app.services.legal_template_workspace import LegalTemplateWorkspace
from app.services.legal_template_formatting import format_template_content
from app.services.template_content_storage import TemplateContentStorage
from app.services.template_trash_cleanup import TemplateTrashCleanup
from app.models.legal_template import LegalTemplate, LegalTemplateVersion

router = APIRouter(prefix="/templates", tags=["Legal Templates"])


def version_response(db, template, version):
    from app.services.content_storage_status import storage_fields
    response = TemplateVersionResponse.model_validate(version).model_copy(
        update=storage_fields(version, system=template.template_scope == "system"))
    if version.content_expired_at is not None:
        return response
    return response.model_copy(update=TemplateContentStorage.resolve(db, template, version))


def version_metadata_response(template, version):
    from app.services.content_storage_status import storage_fields
    return TemplateVersionMetadataResponse.model_validate(version).model_copy(
        update=storage_fields(version, system=template.template_scope == "system"))


def write(db, operation, *args, **kwargs):
    try:
        result = operation(db, *args, **kwargs)
        version = result.get('version') if isinstance(result, dict) else result
        version_id = version.id if isinstance(version, LegalTemplateVersion) else None
        db.commit()
        if version_id is not None:
            from app.services.immediate_content_backup import enqueue
            enqueue(db, LegalTemplateVersion, version_id)
            version = db.get(LegalTemplateVersion, version_id)
            template = db.get(LegalTemplate, version.template_id)
            serialized = version_response(db, template, version)
            if isinstance(result, dict):
                result["version"] = serialized
            else:
                result = serialized
        return result
    except Exception:
        db.rollback()
        raise


@router.get(
    "",
    response_model=TemplateListResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def list_templates(page: int = Query(1, ge=1, le=100000),
                   page_size: int = Query(10, ge=1, le=100),
                   search: str | None = Query(None, max_length=255),
                   legal_category: str | None = None, case_type: str | None = None,
                   template_kind: Literal["primary", "supporting"] | None = None,
                   template_scope: Literal["system", "custom"] | None = None,
                   language_code: str | None = None, include_managed: bool = False,
                   preferred_case_type: str | None = Query(None, max_length=100),
                   db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return Service.list_templates(db, user, page=page, page_size=page_size, search=search,
        legal_category=legal_category, case_type=case_type, template_kind=template_kind,
        template_scope=template_scope, language_code=language_code, include_managed=include_managed,
        preferred_case_type=preferred_case_type)


@router.get(
    "/default",
    response_model=TemplateSelectionResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def default_template(legal_category: str, case_type: str, language_code: str = "en",
                     db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    result = Service.select_default(db, user, legal_category=legal_category,
                                  case_type=case_type, language_code=language_code)
    result["version"] = version_response(db, result["template"], result["version"])
    return result


@router.post(
    "",
    response_model=TemplateSelectionResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_template(data: TemplateCreate, db: Session = Depends(get_db),
                    user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Management.create_custom, user, data)



@router.get(
    "/trash",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.TemplateTrashItem],
    ),
)
def list_template_trash(page: int = Query(1, ge=1, le=100000),
                        page_size: int = Query(10, ge=1, le=100),
                        db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    account_id, _ = Repository.require_admin(user)
    parent = LegalTemplate
    version = LegalTemplateVersion
    scope = (parent.account_id == account_id, parent.template_scope == "custom")
    templates = select(parent.id.label("id"), parent.id.label("template_id"),
                       parent.name.label("name"), literal("template").label("kind"),
                       cast(literal(None), String).label("version_number"),
                       cast(literal(None), String).label("language_code"),
                       parent.deleted_at.label("deleted_at")).where(
                           *scope, parent.deleted_at.is_not(None))
    versions = select(version.id, parent.id, parent.name, literal("version"),
                      cast(version.version_number, String), version.language_code,
                      version.deleted_at).join(parent, parent.id == version.template_id).where(
                          *scope, parent.deleted_at.is_(None), version.deleted_at.is_not(None))
    rows = union_all(templates, versions).subquery()
    total = db.scalar(select(func.count()).select_from(rows))
    items = db.execute(select(rows).order_by(rows.c.deleted_at.desc(), rows.c.id.desc())
                       .offset((page - 1) * page_size).limit(page_size)).mappings().all()
    pages = (total + page_size - 1) // page_size
    result = [
        dict(item) | TemplateTrashCleanup.trash_details(
            db, item["template_id"], item["id"] if item["kind"] == "version" else None)
        for item in items
    ]
    return {"items": result, "pagination": {
        "page": page, "page_size": page_size, "total_records": total,
        "total_pages": pages, "has_next": page < pages, "has_previous": page > 1}}


@router.get(
    "/{template_id}",
    response_model=TemplateResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def get_template(template_id: UUID, include_managed: bool = False,
                 db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return Repository.get_visible(db, user, template_id, include_managed=include_managed)


@router.patch(
    "/{template_id}",
    response_model=TemplateResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def update_template(template_id: UUID, data: TemplateUpdate, db: Session = Depends(get_db),
                    user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Management.update_custom, user, template_id, data)


@router.delete(
    "/{template_id}",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def archive_template(template_id: UUID, db: Session = Depends(get_db),
                     user: LogsbeeUserContext = Depends(get_current_user)):
    write(db, Management.archive_custom, user, template_id)
    return Response(status_code=204)


@router.get(
    "/{template_id}/versions",
    response_model=TemplateVersionListResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def list_versions(template_id: UUID, page: int = Query(1, ge=1, le=100000),
                  page_size: int = Query(10, ge=1, le=100), language_code: str | None = None,
                  include_managed: bool = False, db: Session = Depends(get_db),
                  user: LogsbeeUserContext = Depends(get_current_user)):
    result = Versions.list_versions(db, user, template_id, page=page, page_size=page_size,
                                  language_code=language_code, include_managed=include_managed)
    template = Repository.get_visible(db, user, template_id, include_managed=include_managed)
    result["items"] = [version_metadata_response(template, item) for item in result["items"]]
    return result


@router.get(
    "/{template_id}/versions/{version_id}",
    response_model=TemplateVersionResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def get_version(template_id: UUID, version_id: UUID, include_managed: bool = False,
                db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    template = Repository.get_visible(db, user, template_id, include_managed=include_managed)
    version = Repository.get_version(db, user, template_id, version_id, include_managed=include_managed)
    return version_response(db, template, version)


@router.post(
    "/{template_id}/versions",
    response_model=TemplateVersionResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_version(template_id: UUID, data: TemplateVersionCreate, db: Session = Depends(get_db),
                   user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Versions.create_version, user, template_id, data)


@router.put(
    "/{template_id}/versions/{version_id}",
    response_model=TemplateVersionResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def update_version(template_id: UUID, version_id: UUID, data: TemplateVersionCreate,
                   db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Versions.update_draft, user, template_id, version_id, data)


@router.post(
    "/{template_id}/versions/{version_id}/submit",
    response_model=TemplateVersionResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def submit_version(template_id: UUID, version_id: UUID, system: bool = False,
                   db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Publication.submit, user, template_id, version_id, system=system)


@router.post(
    "/{template_id}/versions/{version_id}/review",
    response_model=TemplateVersionResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def review_version(template_id: UUID, version_id: UUID, data: TemplateReviewRequest, system: bool = False,
                   db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Publication.review, user, template_id, version_id, data, system=system)


@router.post(
    "/{template_id}/versions/{version_id}/publish",
    response_model=TemplateSelectionResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def publish_version(template_id: UUID, version_id: UUID, system: bool = False,
                    db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Publication.publish, user, template_id, version_id, system=system)


@router.post(
    "/{template_id}/preview",
    response_model=TemplatePreviewResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def preview_template(template_id: UUID, data: TemplatePreviewRequest, include_managed: bool = False,
                     db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return Preview.preview(db, user, template_id, data, include_managed=include_managed)


@router.get(
    "/{template_id}/languages",
    response_model=list[str],
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def languages(template_id: UUID, db: Session = Depends(get_db),
              user: LogsbeeUserContext = Depends(get_current_user)):
    return Translation.available_languages(db, user, template_id)


@router.post(
    "/{template_id}/translate",
    response_model=TemplateVersionResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 429, 500, 502, 503, 504),
)
def translate(template_id: UUID, data: TemplateTranslationRequest, db: Session = Depends(get_db),
              user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, Translation.create_system_translation, user, template_id, data)


@router.put(
    "/{template_id}/workspace",
    response_model=TemplateWorkspaceResult,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def save_workspace(template_id: UUID, data: TemplateWorkspaceSave,
                   db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return WorkspaceAnalysis.save_and_activate(db, user, template_id, **data.model_dump())


@router.post(
    "/{template_id}/format",
    response_model=TemplateFormatResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 429, 500, 502, 503, 504),
)
def format_template(template_id: UUID, data: TemplateFormatRequest,
                    db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    template = Repository.get_managed(db, user, template_id)
    if template.deleted_at is not None or template.status == "archived":
        raise HTTPException(409, "Archived templates cannot be formatted.")
    # Release the read transaction before the external formatting request.
    db.rollback()
    formatted, local_fallback = format_template_content(
        data.original_content_html, "ai", db=db, user=user)
    if local_fallback:
        raise HTTPException(422, "AI could not safely format the template. Original content retained. Please retry.")
    return {"formatted_content_html": formatted, "formatting_method": "ai"}


@router.post(
    "/{template_id}/versions/{version_id}/revision",
    response_model=TemplateVersionResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_workspace_revision(template_id: UUID, version_id: UUID,
                              db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return write(db, LegalTemplateWorkspace.create_revision, user, template_id, version_id)


@router.post(
    "/{template_id}/restore",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def restore_template(template_id: UUID, db: Session = Depends(get_db),
                     user: LogsbeeUserContext = Depends(get_current_user)):
    write(db, Management.restore_custom, user, template_id)
    return Response(status_code=204)


@router.delete(
    "/{template_id}/versions/{version_id}",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def delete_template_version(template_id: UUID, version_id: UUID,
                            db: Session = Depends(get_db),
                            user: LogsbeeUserContext = Depends(get_current_user)):
    write(db, Management.set_version_deleted, user, template_id, version_id, deleted=True)
    return Response(status_code=204)


@router.post(
    "/{template_id}/versions/{version_id}/restore",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def restore_template_version(template_id: UUID, version_id: UUID,
                             db: Session = Depends(get_db),
                             user: LogsbeeUserContext = Depends(get_current_user)):
    write(db, Management.set_version_deleted, user, template_id, version_id, deleted=False)
    return Response(status_code=204)


DELETION_BLOCKERS = {
    "document_reference": "An existing document uses this template version.",
    "case_reference": "An existing case uses this template version.",
    "repository_content": "This item contains protected repository content.",
    "shared_file_reference": "Another DocsBee record uses this Google Drive file.",
    "incomplete_storage_metadata": "DocsBee could not verify this item's Google Drive storage metadata.",
}


def permanent_deletion_response(db, user, template_id, version_id=None):
    outcome, reasons = write(db, TemplateTrashCleanup.purge, user, template_id, version_id, dry_run=False)
    if outcome == "retained":
        raise HTTPException(409, " ".join(DELETION_BLOCKERS[reason] for reason in reasons))
    if outcome == "queued":
        return JSONResponse(status_code=202, content={"status": "queued"})
    return Response(status_code=204)


@router.delete(
    "/{template_id}/permanent",
    status_code=204,
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        extra={202: {'model': contracts.CleanupQueued, 'description': 'Drive cleanup queued'}},
    ),
)
def permanently_delete_template(template_id: UUID, db: Session = Depends(get_db),
                                user: LogsbeeUserContext = Depends(get_current_user)):
    return permanent_deletion_response(db, user, template_id)


@router.delete(
    "/{template_id}/versions/{version_id}/permanent",
    status_code=204,
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        extra={202: {'model': contracts.CleanupQueued, 'description': 'Drive cleanup queued'}},
    ),
)
def permanently_delete_template_version(template_id: UUID, version_id: UUID,
                                        db: Session = Depends(get_db),
                                        user: LogsbeeUserContext = Depends(get_current_user)):
    return permanent_deletion_response(db, user, template_id, version_id)
