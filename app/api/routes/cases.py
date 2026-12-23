from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts

import uuid
from typing import Literal
from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user, get_access_token
from app.db.session import get_db
from app.schemas.case import CaseDraftFormatRequest, CaseDraftFormatResponse, CaseCreationRequest, CaseCreationResponse, CaseUpdate, CaseResponse, CaseListResponse, CaseStatus
from app.schemas.logsbee import LogsbeeUserContext
from app.services.case_service import CaseService

from app.schemas.case import CaseOutcomeUpdate, CasePerformanceResponse
from app.services.case_outcome import update_outcome, performance

router = APIRouter(tags=["Cases"])

@router.get("/cases/performance", response_model=CasePerformanceResponse,
            responses=api_responses(401, 403, 422, 500, 502, 503))
def case_performance(db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return performance(db, user)


@router.patch("/cases/{case_id}/outcome", response_model=CaseResponse,
              responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503))
def save_case_outcome(case_id: uuid.UUID, data: CaseOutcomeUpdate, db: Session = Depends(get_db),
                      user: LogsbeeUserContext = Depends(get_current_user)):
    return update_outcome(db, user, case_id, data)


@router.get(
    "/cases",
    response_model=CaseListResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def all_cases(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
              search: str | None = Query(None, max_length=255), status: CaseStatus | None = None,
              archived: Literal["active", "archived", "all"] = "active",
              db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.client_service import ClientService
    from app.repositories.case_repository import CaseRepository
    account_id, user_id, admin = ClientService.require_permission(user, "cases.view")
    items, total = CaseRepository.list(db, None, page, page_size, search, status, archived, None if admin else user_id, account_id)
    return {"items": items, "pagination": {"page": page, "page_size": page_size, "total_records": total,
        "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size<total, "has_previous": page>1}}



@router.post(
    "/clients/{client_id}/cases",
    response_model=CaseCreationResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_case(client_id: uuid.UUID, data: CaseCreationRequest, db: Session = Depends(get_db),
                user: LogsbeeUserContext = Depends(get_current_user),
                access_token: str = Depends(get_access_token)):
    from app.services.atomic_case_creation import AtomicCaseCreation
    result = AtomicCaseCreation.create(db, user, client_id, data, access_token)
    from app.services.case_document_backup import backup_committed_case_document, backup_committed_case_version
    backup_committed_case_document(db, user, result.primary_document_id or result.draft_document_id)
    backup_committed_case_version(db, user, result.draft_document_id, result.draft_version_id)
    return result


@router.post(
    "/clients/{client_id}/cases/draft-format",
    response_model=CaseDraftFormatResponse,
    responses=api_responses(400, 401, 403, 404, 409, 413, 422, 429, 500, 502, 503, 504),
)
def format_case_draft(client_id: uuid.UUID, data: CaseDraftFormatRequest,
                      db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    """Explicit, stateless formatting of an authorized user's unsaved draft."""
    from app.services.client_service import ClientService
    from app.services.document_formatting_service import DocumentFormattingService, sanitize_editor_html
    client = ClientService.get_visible(db, user, client_id, "cases.create")
    ClientService.get_visible(db, user, client_id, "clients.view")
    ClientService.require_permission(user, "cases.view")
    CaseService.require_active(client)
    safe_html, _ = sanitize_editor_html(data.content)
    source, images = DocumentFormattingService.prepare_source_with_image_placeholders(safe_html)
    db.rollback()
    structured, html = DocumentFormattingService.format_transcript(
        source, drafting_mode=False, document_mode="format", document_title=data.title, operation="case_draft",
    )
    if structured.get("formatting_fallback"):
        raise HTTPException(422, "AI could not produce a safe formatting result. Original draft retained.")
    if images:
        html = DocumentFormattingService.restore_embedded_images(html, images)
    html, _ = sanitize_editor_html(html)
    return {"content_html": html}


@router.post(
    "/clients/{client_id}/cases/template-prepare",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 429, 500, 502, 503, 504,
        success=contracts.TemplatePrepared,
    ),
)
def prepare_case_template(client_id: uuid.UUID, data: CaseCreationRequest,
                          method: Literal["ai"] = Query("ai"),
                          db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_analysis import CaseTemplateAnalysis
    return CaseTemplateAnalysis.prepare(db, user, client_id, data, method)


@router.post(
    "/clients/{client_id}/cases/template-preview",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.CasePreview,
    ),
)
def preview_case(client_id: uuid.UUID, data: CaseCreationRequest, db: Session = Depends(get_db),
                 user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_creation_preview import CaseCreationPreview
    from app.services.client_service import ClientService
    ClientService.get_visible(db, user, client_id, "clients.view")
    return CaseCreationPreview.prepare(db, user, client_id, data)


@router.get(
    "/clients/{client_id}/cases",
    response_model=CaseListResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def list_cases(client_id: uuid.UUID, page: int = Query(1, ge=1),
               page_size: int = Query(10, ge=1, le=100),
               search: str | None = Query(None, max_length=255),
               status: CaseStatus | None = None,
               archived: Literal["active", "archived", "all"] = "active",
               db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return CaseService.list(db, user, client_id, page, page_size, search, status, archived)


@router.get(
    "/cases/{case_id}",
    response_model=CaseResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def get_case(case_id: uuid.UUID, db: Session = Depends(get_db),
             user: LogsbeeUserContext = Depends(get_current_user)):
    return CaseService.get_visible(db, user, case_id)[0]


@router.patch(
    "/cases/{case_id}",
    response_model=CaseResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def update_case(case_id: uuid.UUID, data: CaseUpdate, db: Session = Depends(get_db),
                user: LogsbeeUserContext = Depends(get_current_user)):
    return CaseService.update(db, user, case_id, data)


@router.post(
    "/cases/{case_id}/archive",
    response_model=CaseResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def archive_case(case_id: uuid.UUID, db: Session = Depends(get_db),
                 user: LogsbeeUserContext = Depends(get_current_user)):
    return CaseService.set_archived(db, user, case_id, True)


@router.post(
    "/cases/{case_id}/restore",
    response_model=CaseResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def restore_case(case_id: uuid.UUID, db: Session = Depends(get_db),
                 user: LogsbeeUserContext = Depends(get_current_user)):
    return CaseService.set_archived(db, user, case_id, False)


@router.get(
    "/cases/{case_id}/documents",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.LinkedDocumentResponse],
    ),
)
def list_case_documents(case_id: uuid.UUID, page: int = Query(1, ge=1),
                        page_size: int = Query(10, ge=1, le=100),
                        db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.document_association_service import DocumentAssociationService
    case, _ = CaseService.get_visible(db, user, case_id)
    return DocumentAssociationService.list(db, user, case.client_id, case_id, page, page_size)


@router.get(
    "/cases/{case_id}/assignments",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.Page[contracts.CaseAssignment],
    ),
)
def list_case_assignments(case_id: uuid.UUID, page: int = Query(1, ge=1),
                          page_size: int = Query(10, ge=1, le=100),
                          db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.models.client import CaseAssignment
    case, _ = CaseService.get_visible(db, user, case_id, "clients.assign")
    q = db.query(CaseAssignment).filter_by(account_id=case.account_id, case_id=case.id)
    total = q.count()
    rows = q.order_by(CaseAssignment.assigned_at.desc(), CaseAssignment.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    return {"items": [{"user_id": row.user_id, "assigned_at": row.assigned_at} for row in rows],
            "pagination": {"page": page, "page_size": page_size, "total_records": total,
                           "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size<total, "has_previous": page>1}}


@router.put(
    "/cases/{case_id}/assignments/{user_id}",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def assign_lawyer(case_id: uuid.UUID, user_id: uuid.UUID,
                  db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user),
                  access_token: str = Depends(get_access_token)):
    from app.models.client import CaseAssignment
    from app.integrations.logsbee.client import logsbee_client
    from app.services.client_service import ClientService
    from fastapi import Response
    case, client = CaseService.get_visible(db, user, case_id, "clients.assign", lock=True)
    CaseService.require_active(client)
    if case.is_archived:
        raise HTTPException(409, "Restore the case first.")
    member = logsbee_client.get_member_summary(access_token, user_id)
    if not member or member.get("account_id") != str(case.account_id) or member.get("id") != str(user_id):
        raise HTTPException(404, "Lawyer not found in your organization.")
    if member.get("can_view_clients") is not True or member.get("can_view_cases") is not True:
        raise HTTPException(422, "Lawyer requires clients.view and cases.view permissions.")
    if not db.query(CaseAssignment).filter_by(account_id=case.account_id, case_id=case.id, user_id=user_id).first():
        db.add(CaseAssignment(account_id=case.account_id, client_id=case.client_id, case_id=case.id,
                              user_id=user_id, assigned_by=uuid.UUID(user.id)))
    ClientService.commit(db)
    return Response(status_code=204)


@router.delete(
    "/cases/{case_id}/assignments/{user_id}",
    status_code=204,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def remove_lawyer(case_id: uuid.UUID, user_id: uuid.UUID,
                  db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.models.client import CaseAssignment
    from app.services.client_service import ClientService
    from fastapi import Response
    case, _ = CaseService.get_visible(db, user, case_id, "clients.assign", lock=True)
    db.query(CaseAssignment).filter_by(account_id=case.account_id, case_id=case.id, user_id=user_id).delete()
    ClientService.commit(db)
    return Response(status_code=204)


from pydantic import BaseModel, ConfigDict, Field
from app.schemas.legal_template import InputValue, TemplateListResponse


class CaseTemplateDetailsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, InputValue] = Field(max_length=200)


@router.get(
    "/cases/{case_id}/template-details",
    responses=api_responses(
        401, 403, 404, 410, 422, 500, 502, 503,
        success=contracts.CaseTemplateState,
    ),
)
def get_template_details(case_id: uuid.UUID, db: Session = Depends(get_db),
                         user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_completion import CaseTemplateCompletion
    return CaseTemplateCompletion.inspect(db, user, case_id)


@router.patch(
    "/cases/{case_id}/template-details",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.CaseTemplateState,
    ),
)
def update_template_details(case_id: uuid.UUID, data: CaseTemplateDetailsUpdate,
                            db: Session = Depends(get_db),
                            user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_completion import CaseTemplateCompletion
    return CaseTemplateCompletion.update(db, user, case_id, data.values)


class TemplateRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refresh_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    preserve_manual_edits: bool = False


@router.post(
    "/cases/{case_id}/template-refresh",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.CaseTemplateCompleted,
    ),
)
def refresh_template_document(case_id: uuid.UUID, data: TemplateRefreshRequest, db: Session = Depends(get_db),
                              user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_completion import CaseTemplateCompletion
    result = CaseTemplateCompletion.complete(db, user, case_id, refresh=True, expected_refresh_token=data.refresh_token, preserve_manual_edits=data.preserve_manual_edits)
    from app.services.case_document_backup import backup_committed_case_document
    backup_committed_case_document(db, user, result["primary_document_id"])
    from app.services.case_document_backup import backup_committed_case_version
    backup_committed_case_version(db, user, result["primary_document_id"], result.get("preserved_version_id"))
    return result


@router.post(
    "/cases/{case_id}/finalize",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 500, 502, 503,
        success=contracts.CaseTemplateCompleted,
    ),
)
def finalize_case(case_id: uuid.UUID, db: Session = Depends(get_db),
                  user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_completion import CaseTemplateCompletion
    return CaseTemplateCompletion.complete(db, user, case_id, finalize=True)


@router.get(
    "/cases/{case_id}/supporting-templates",
    response_model=TemplateListResponse,
    responses=api_responses(401, 403, 404, 410, 422, 500, 502, 503),
)
def list_supporting_templates(
    case_id: uuid.UUID,
    page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(10, ge=1, le=100),
    language_code: str | None = Query(None, min_length=2, max_length=35),
    template_scope: Literal["system", "custom"] | None = None,
    search: str | None = Query(None, max_length=255),
    db: Session = Depends(get_db),
    user: LogsbeeUserContext = Depends(get_current_user),
):
    from app.services.case_supporting_templates import CaseSupportingTemplates
    return CaseSupportingTemplates.list(
        db, user, case_id, page=page, page_size=page_size,
        language_code=language_code, template_scope=template_scope, search=search,
    )


from app.schemas.legal_template import TemplateRequest, TemplatePreviewRequest, TemplatePreviewResponse
from pydantic import field_validator


class SupportingDocumentPreviewRequest(TemplateRequest):
    template_id: uuid.UUID
    version_id: uuid.UUID
    values: dict[str, InputValue] = Field(default_factory=dict, max_length=200)

    @field_validator("values")
    @classmethod
    def limit_values(cls, values):
        return TemplatePreviewRequest.limit_values(values)


class SupportingDocumentCreateRequest(SupportingDocumentPreviewRequest):
    title: str = Field(min_length=1, max_length=255)
    mode: Literal["draft", "finalize"] = "draft"

    @field_validator("title")
    @classmethod
    def title_required(cls, value):
        if not value.strip():
            raise ValueError("Document title is required.")
        return value.strip()


class CaseDocumentCreated(BaseModel):
    document_id: uuid.UUID


@router.post(
    "/cases/{case_id}/supporting-documents/prepare",
    responses=api_responses(
        401, 403, 404, 409, 410, 422, 429, 500, 502, 503, 504,
        success=contracts.TemplatePrepared,
    ),
)
def prepare_supporting_template(case_id: uuid.UUID, data: SupportingDocumentPreviewRequest,
                                method: Literal["ai"] = Query("ai"),
                                db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_template_analysis import CaseTemplateAnalysis
    return CaseTemplateAnalysis.prepare_supporting(db, user, case_id, data.template_id, data.version_id, method)


@router.post(
    "/cases/{case_id}/supporting-documents/preview",
    response_model=TemplatePreviewResponse,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def preview_supporting_document(case_id: uuid.UUID, data: SupportingDocumentPreviewRequest,
                                db: Session = Depends(get_db),
                                user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_supporting_preview import CaseSupportingPreview
    return CaseSupportingPreview.prepare(db, user, case_id, data.template_id,
                                         data.version_id, data.values)


@router.post(
    "/cases/{case_id}/supporting-documents",
    response_model=CaseDocumentCreated,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_supporting_document(case_id: uuid.UUID, data: SupportingDocumentCreateRequest,
                               db: Session = Depends(get_db),
                               user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_supporting_document import CaseSupportingDocument
    from app.services.case_document_backup import backup_committed_case_document
    document_id = CaseSupportingDocument.create(db, user, case_id, data)
    backup_committed_case_document(db, user, document_id)
    return {"document_id": document_id}


class BlankCaseDocumentRequest(TemplateRequest):
    title: str = Field(min_length=1, max_length=255)
    language_code: str | None = Field(default=None, min_length=2, max_length=35)

    @field_validator("title")
    @classmethod
    def title_required(cls, value):
        if not value.strip():
            raise ValueError("Document title is required.")
        return value.strip()


@router.post(
    "/cases/{case_id}/blank-documents",
    response_model=CaseDocumentCreated,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 410, 422, 500, 502, 503),
)
def create_blank_case_document(case_id: uuid.UUID, data: BlankCaseDocumentRequest,
                               db: Session = Depends(get_db),
                               user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_blank_document import CaseBlankDocument
    from app.services.case_document_backup import backup_committed_case_document
    document_id = CaseBlankDocument.create(db, user, case_id, data)
    backup_committed_case_document(db, user, document_id)
    return {"document_id": document_id}
