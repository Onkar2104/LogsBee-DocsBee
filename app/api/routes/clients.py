from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user, get_access_token
from app.db.session import get_db
from app.schemas.client import ClientCreate, ClientUpdate, ClientResponse, ClientListResponse, ClientAssignmentCreate, ClientAssignmentResponse, ClientAssignmentListResponse
from app.schemas.logsbee import LogsbeeUserContext
from app.services.client_service import ClientService

router = APIRouter(prefix="/clients", tags=["Clients"])


@router.post(
    "/",
    response_model=ClientResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def create_client(data: ClientCreate, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.create(db, user, data)


@router.get(
    "/",
    response_model=ClientListResponse,
    responses=api_responses(401, 403, 404, 422, 500, 502, 503),
)
def list_clients(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
                 search: str | None = Query(None, max_length=255),
                 archived: Literal["active", "archived", "all"] = "active",
                 db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.list(db, user, page, page_size, search, archived)


@router.get(
    "/{client_id}",
    response_model=ClientResponse,
    responses=api_responses(401, 403, 404, 422, 500, 502, 503),
)
def get_client(client_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.get_visible(db, user, client_id)


@router.patch(
    "/{client_id}",
    response_model=ClientResponse,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def update_client(client_id: uuid.UUID, data: ClientUpdate, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.update(db, user, client_id, data)


@router.post(
    "/{client_id}/archive",
    response_model=ClientResponse,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def archive_client(client_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.set_archived(db, user, client_id, True)


@router.post(
    "/{client_id}/restore",
    response_model=ClientResponse,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def restore_client(client_id: uuid.UUID, db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.set_archived(db, user, client_id, False)


@router.get(
    "/{client_id}/assignments",
    response_model=ClientAssignmentListResponse,
    responses=api_responses(401, 403, 404, 422, 500, 502, 503),
)
def list_assignments(client_id: uuid.UUID, page: int = Query(1, ge=1),
                     page_size: int = Query(10, ge=1, le=100),
                     db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    return ClientService.list_assignments(db, user, client_id, page, page_size)


@router.post(
    "/{client_id}/assignments",
    response_model=ClientAssignmentResponse,
    status_code=201,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def assign_user(client_id: uuid.UUID, data: ClientAssignmentCreate,
                db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user),
                access_token: str = Depends(get_access_token)):
    return ClientService.assign_user(db, user, client_id, data.user_id, access_token)


@router.delete(
    "/{client_id}/assignments/{user_id}",
    status_code=204,
    response_class=Response,
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def remove_assignment(client_id: uuid.UUID, user_id: uuid.UUID,
                      db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    ClientService.remove_assignment(db, user, client_id, user_id)
    return Response(status_code=204)


@router.get(
    "/{client_id}/documents",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.LinkedDocumentResponse],
    ),
)
def list_client_documents(client_id: uuid.UUID, page: int = Query(1, ge=1),
                          page_size: int = Query(10, ge=1, le=100),
                          db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.document_association_service import DocumentAssociationService
    return DocumentAssociationService.list(db, user, client_id, None, page, page_size)


@router.get(
    "/{client_id}/summary",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.ClientSummary),
)
def client_summary(client_id: uuid.UUID, db: Session = Depends(get_db),
                   user: LogsbeeUserContext = Depends(get_current_user)):
    from app.services.case_service import CaseService
    from app.services.document_association_service import DocumentAssociationService
    from fastapi import HTTPException
    ClientService.get_visible(db, user, client_id)
    result = {"total_cases": None, "active_cases": None, "documents": None}
    try:
        result["total_cases"] = CaseService.list(db, user, client_id, 1, 1, None, None, "all")["pagination"]["total_records"]
        result["active_cases"] = CaseService.list(db, user, client_id, 1, 1, None, "active", "active")["pagination"]["total_records"]
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
    result["documents"] = DocumentAssociationService.list(db, user, client_id, None, 1, 1)["pagination"]["total_records"]
    return result


@router.get(
    "/{client_id}/case-lawyers",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.CaseLawyer],
    ),
)
def list_case_lawyers(client_id: uuid.UUID, page: int = Query(1, ge=1),
                      page_size: int = Query(10, ge=1, le=100),
                      db: Session = Depends(get_db), user: LogsbeeUserContext = Depends(get_current_user)):
    from app.models.client import CaseAssignment, ClientCase
    client = ClientService.get_visible(db, user, client_id, "clients.assign")
    _, user_id, admin = ClientService.require_permission(user, "clients.assign")
    q = db.query(CaseAssignment, ClientCase).join(ClientCase,
        (ClientCase.id == CaseAssignment.case_id) &
        (ClientCase.account_id == CaseAssignment.account_id) &
        (ClientCase.client_id == CaseAssignment.client_id)).filter(
        CaseAssignment.account_id == client.account_id, CaseAssignment.client_id == client.id)
    if not admin:
        visible = db.query(CaseAssignment.case_id).filter_by(
            account_id=client.account_id, client_id=client.id, user_id=user_id)
        q = q.filter(ClientCase.id.in_(visible))
    total = q.count()
    rows = q.order_by(CaseAssignment.assigned_at.desc(), CaseAssignment.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    return {"items": [{"id": assignment.id, "user_id": assignment.user_id,
                       "case_id": case.id, "case_title": case.case_title,
                       "is_archived": case.is_archived} for assignment, case in rows],
            "pagination": {"page": page, "page_size": page_size, "total_records": total,
                           "total_pages": (total+page_size-1)//page_size,
                           "has_next": page*page_size<total, "has_previous": page>1}}
