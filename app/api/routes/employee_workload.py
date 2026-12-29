from app.core.api_errors import FieldValidationError
from app.api.openapi_responses import api_responses
from app.schemas import response_contracts as contracts

import uuid
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from app.models.employee_audit import EmployeeAudit
from pydantic import BaseModel, ConfigDict, Field
from app.api.routes.preferences import _get_or_create
from sqlalchemy.orm import Session
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from app.api.dependencies.current_user import get_current_user, get_access_token
from app.db.session import get_db
from app.integrations.logsbee.client import logsbee_client
from app.models.client import Client, ClientAssignment, CaseAssignment
from app.models.document import Document
from app.services.client_service import ClientService

router = APIRouter(prefix="/employees", tags=["Employee workload"])

def scope(user):
    account, actor, admin = ClientService.require_permission(user, "clients.assign")
    if not admin:
        raise HTTPException(403, "Organization administrator required.")
    return account, actor

def employee(token, account, employee_id):
    try:
        with httpx.Client(base_url=logsbee_client.base_url, timeout=logsbee_client.timeout) as client:
            response = client.get(f"/api/employees/{employee_id}", headers={"Authorization": f"Bearer {token}"})
        if response.status_code == 404:
            raise HTTPException(404, "Employee not found.")
        if response.is_error:
            raise HTTPException(503, "Employee verification unavailable.")
        data = response.json()
        if data.get("account_id") != str(account) or data.get("id") != str(employee_id):
            raise HTTPException(404, "Employee not found.")
        return data
    except (httpx.RequestError, ValueError):
        raise HTTPException(503, "Employee verification unavailable.")

def counts(db, account, employee_id):
    return {
        "assigned_clients": db.query(ClientAssignment).filter_by(account_id=account, user_id=employee_id).count(),
        "assigned_cases": db.query(CaseAssignment).filter_by(account_id=account, user_id=employee_id).count(),
        "documents": db.query(Document).filter_by(account_id=account, owner_user_id=employee_id, is_deleted=False).count(),
    }

@router.get(
    "/{employee_id}/workload",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.Workload),
)
def workload(employee_id: uuid.UUID, db: Session = Depends(get_db), user=Depends(get_current_user), token: str = Depends(get_access_token)):
    account, _ = scope(user)
    employee(token, account, employee_id)
    return counts(db, account, employee_id)

class Transfer(BaseModel):
    target_user_id: uuid.UUID

@router.post(
    "/{employee_id}/reassign",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.TransferResult,
    ),
)
def reassign(employee_id: uuid.UUID, data: Transfer, db: Session = Depends(get_db), user=Depends(get_current_user), token: str = Depends(get_access_token)):
    account, actor = scope(user)
    target = data.target_user_id
    if target == employee_id:
        raise FieldValidationError(["body", "target_user_id"], "employee_same")
    employee(token, account, employee_id)
    recipient = employee(token, account, target)
    member = logsbee_client.get_member_summary(token, target)
    if recipient.get("is_active") is not True or recipient.get("is_deleted") is not False or member.get("account_id") != str(account) or member.get("id") != str(target) or member.get("can_view_clients") is not True or member.get("can_view_cases") is not True:
        raise FieldValidationError(["body", "target_user_id"], "employee_ineligible")
    # Lock parent clients in deterministic order, matching existing assignment routes.
    db.query(Client).filter_by(account_id=account).order_by(Client.id).with_for_update().all()
    clients = db.query(ClientAssignment).filter_by(account_id=account, user_id=employee_id).all()
    cases = db.query(CaseAssignment).filter_by(account_id=account, user_id=employee_id).all()
    try:
        for client_id in {row.client_id for row in clients + cases}:
            if not db.query(ClientAssignment).filter_by(account_id=account, client_id=client_id, user_id=target).first():
                db.add(ClientAssignment(account_id=account, client_id=client_id, user_id=target, assigned_by=actor))
        for row in cases:
            if not db.query(CaseAssignment).filter_by(account_id=account, case_id=row.case_id, user_id=target).first():
                db.add(CaseAssignment(account_id=account, client_id=row.client_id, case_id=row.case_id, user_id=target, assigned_by=actor))
            db.delete(row)
        for row in clients:
            db.delete(row)
        db.add(EmployeeAudit(account_id=account, actor_id=actor, employee_id=employee_id, action='assignments_transferred', details={'target_user_id': str(target), 'clients': len(clients), 'cases': len(cases)}))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Assignments changed concurrently. Please retry.")
    return {"transferred_clients": len(clients), "transferred_cases": len(cases), "remaining": counts(db, account, employee_id)}


class EmployeePreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_language: str | None = Field(default=None, min_length=2, max_length=12,
                                          pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]+)?$")
    automatic_backup_enabled: bool | None = None

def preference_values(row):
    return {"default_language": row.default_language,
            "automatic_backup_enabled": row.automatic_backup_enabled}

def verify_settings_target(user, token, employee_id):
    account, _ = scope(user)
    target = employee(token, account, employee_id)
    if target.get("is_deleted") is not False:
        raise HTTPException(409, "Restore the employee before managing preferences.")

@router.get(
    "/{employee_id}/preferences",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.EmployeePreferences,
    ),
)
def employee_preferences(employee_id: uuid.UUID, db: Session = Depends(get_db),
                         user=Depends(get_current_user), token: str = Depends(get_access_token)):
    verify_settings_target(user, token, employee_id)
    return preference_values(_get_or_create(db, employee_id))

@router.patch(
    "/{employee_id}/preferences",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.EmployeePreferences,
    ),
)
def update_employee_preferences(employee_id: uuid.UUID, payload: EmployeePreferencesUpdate,
                                db: Session = Depends(get_db), user=Depends(get_current_user),
                                token: str = Depends(get_access_token)):
    verify_settings_target(user, token, employee_id)
    changes = payload.model_dump(exclude_unset=True)
    for field, value in changes.items():
        if value is None:
            raise FieldValidationError(["body", field], "null_preference")
    row = _get_or_create(db, employee_id)
    account, actor = scope(user)
    before = preference_values(row)
    for field, value in changes.items():
        setattr(row, field, value)
    after = preference_values(row)
    if before != after:
        db.add(EmployeeAudit(account_id=account, actor_id=actor, employee_id=employee_id, action='preferences_updated', details={'before': before, 'after': after}))
    db.commit()
    db.refresh(row)
    return preference_values(row)


@router.get(
    "/activity",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.EmployeeActivity],
    ),
)
def activity(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100),
             db: Session = Depends(get_db), user=Depends(get_current_user)):
    account, _ = scope(user)
    q = db.query(EmployeeAudit).filter_by(account_id=account)
    total = q.count()
    rows = q.order_by(EmployeeAudit.created_at.desc(), EmployeeAudit.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    return {"items": [{"id": r.id, "actor_id": r.actor_id, "employee_id": r.employee_id,
                       "action": r.action, "details": r.details, "created_at": r.created_at} for r in rows],
            "pagination": {"page": page, "page_size": page_size, "total_records": total,
                           "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size<total, "has_previous": page>1}}


@router.get(
    "/{employee_id}/deletion-readiness",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.DeletionReadiness),
)
def deletion_readiness(employee_id: uuid.UUID, db: Session = Depends(get_db),
                       user=Depends(get_current_user), token: str = Depends(get_access_token)):
    """Advisory preflight only; never authorizes a deletion transaction."""
    account, actor = scope(user)
    target = employee(token, account, employee_id)
    workload = counts(db, account, employee_id)
    blockers = []
    if employee_id == actor or str(target.get("role_name") or "").strip().lower() in {"admin", "super admin"}:
        blockers.append("administrator_protected")
    if target.get("is_deleted") is not False:
        blockers.append("employee_deleted_or_status_unknown")
    if target.get("is_active") is not False:
        blockers.append("deactivation_required")
    if workload["assigned_clients"] or workload["assigned_cases"]:
        blockers.append("reassignment_required")
    return {"workload": workload, "prerequisites_met": not blockers,
            "deletion_enabled": False, "blockers": blockers + ["atomic_deletion_guard_pending"]}


@router.post(
    "/{employee_id}/prepare-deletion",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.PrepareDeletion,
    ),
)
def prepare_deletion(employee_id: uuid.UUID, db: Session = Depends(get_db),
                     user=Depends(get_current_user), token: str = Depends(get_access_token)):
    """Persist a fail-closed assignment block; does not delete identity."""
    account, actor = scope(user)
    target = employee(token, account, employee_id)
    if employee_id == actor or str(target.get("role_name") or "").strip().lower() in {"admin", "super admin"}:
        raise HTTPException(403, "Administrator accounts are protected.")
    if target.get("is_active") is not False or target.get("is_deleted") is not False:
        raise HTTPException(409, "Employee must be inactive and not deleted.")
    params = {"account": account, "employee": employee_id}
    db.execute(text("""
        INSERT INTO employee_assignment_guards (account_id, user_id, blocked)
        VALUES (:account, :employee, true)
        ON CONFLICT (account_id, user_id) DO UPDATE SET blocked = true
    """), params)
    # Recheck after acquiring the guard row lock.
    target = employee(token, account, employee_id)
    if target.get("is_active") is not False or target.get("is_deleted") is not False:
        db.rollback()
        raise HTTPException(409, "Employee status changed. Retry.")
    workload = counts(db, account, employee_id)
    db.add(EmployeeAudit(account_id=account, actor_id=actor, employee_id=employee_id,
                         action="employee_assignment_blocked", details={
                             "assigned_clients": workload["assigned_clients"],
                             "assigned_cases": workload["assigned_cases"]}))
    db.commit()
    return {"assignments_blocked": True, "workload": workload,
            "reassignment_required": bool(workload["assigned_clients"] or workload["assigned_cases"]),
            "deletion_enabled": False}


@router.get(
    "/{employee_id}/deletion-authorization",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.DeletionAuthorization,
    ),
)
def deletion_authorization(employee_id: uuid.UUID, db: Session = Depends(get_db),
                           user=Depends(get_current_user), token: str = Depends(get_access_token)):
    """Read-only authorization evidence. Never releases the durable guard."""
    account, actor = scope(user)
    target = employee(token, account, employee_id)
    if employee_id == actor or str(target.get("role_name") or "").strip().lower() in {"admin", "super admin"}:
        raise HTTPException(403, "Administrator accounts are protected.")
    if target.get("is_active") is not False or target.get("is_deleted") is not False:
        raise HTTPException(409, "Employee must be inactive and not deleted.")
    blocked = db.execute(text("""
        SELECT blocked FROM employee_assignment_guards
        WHERE account_id = :account AND user_id = :employee FOR UPDATE
    """), {"account": account, "employee": employee_id}).scalar_one_or_none()
    if blocked is not True:
        raise HTTPException(409, "Prepare deletion first.")
    workload = counts(db, account, employee_id)
    if workload["assigned_clients"] or workload["assigned_cases"]:
        raise HTTPException(409, "Reassign all clients and cases first.")
    return {"account_id": str(account), "employee_id": str(employee_id),
            "actor_id": str(actor), "assignments_blocked": True,
            "assigned_clients": 0, "assigned_cases": 0}


@router.post(
    "/{employee_id}/recover-assignments",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.RecoverAssignments,
    ),
)
def recover_assignments(employee_id: uuid.UUID, db: Session = Depends(get_db),
                        user=Depends(get_current_user), token: str = Depends(get_access_token)):
    """Release a freeze only after identity reactivation has committed."""
    account, actor = scope(user)
    params = {"account": account, "employee": employee_id}
    blocked = db.execute(text("""
        SELECT blocked FROM employee_assignment_guards
        WHERE account_id = :account AND user_id = :employee FOR UPDATE
    """), params).scalar_one_or_none()
    # Verify committed identity status while holding the guard lock.
    target = employee(token, account, employee_id)
    if target.get("is_active") is not True or target.get("is_deleted") is not False:
        raise HTTPException(409, "Restore and activate the employee before recovering assignments.")
    if blocked is True:
        db.execute(text("""
            UPDATE employee_assignment_guards SET blocked = false
            WHERE account_id = :account AND user_id = :employee
        """), params)
        db.add(EmployeeAudit(account_id=account, actor_id=actor, employee_id=employee_id,
                             action="employee_assignment_unblocked", details={}))
    db.commit()
    return {"assignments_blocked": False, "changed": blocked is True}
