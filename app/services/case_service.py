from app.core.api_errors import CodedHTTPException, ErrorCode, FieldValidationError
from datetime import datetime, timezone
from fastapi import HTTPException

from app.models.client import ClientCase, CaseAssignment, ClientAssignment
from app.repositories.case_repository import CaseRepository
from app.schemas.case import validate_dates
from app.services.client_service import ClientService


class CaseService:
    @staticmethod
    def require_active(client):
        if client.is_archived:
            raise HTTPException(409, "Restore the client before modifying cases.")

    @classmethod
    def get_visible(cls, db, user, case_id, permission="cases.view", lock=False):
        account_id, user_id, admin = ClientService.require_permission(user, permission)
        case = CaseRepository.get(db, account_id, case_id)
        if case is None:
            raise HTTPException(404, "Case not found.")
        # Lock parent first, matching assignment and client archive operations.
        client = ClientService.get_visible(db, user, case.client_id, permission, lock=lock)
        if not admin and not (db.query(ClientAssignment).filter_by(account_id=account_id, client_id=case.client_id, user_id=user_id).first() or db.query(CaseAssignment).filter_by(account_id=account_id, client_id=case.client_id, case_id=case.id, user_id=user_id).first()):
            raise HTTPException(404, "Case not found.")
        if lock:
            db.refresh(case)
        return case, client

    @classmethod
    def create(cls, db, user, client_id, data):
        account_id, user_id, admin = ClientService.require_permission(user, "cases.create")
        client = ClientService.get_visible(db, user, client_id, "cases.create", lock=True)
        cls.require_active(client)
        case = ClientCase(account_id=account_id, client_id=client.id, created_by=user_id, **data.model_dump(exclude={'payment_details'}))
        db.add(case)
        db.flush()
        if not admin:
            db.add(CaseAssignment(account_id=account_id, client_id=client.id, case_id=case.id, user_id=user_id, assigned_by=user_id))
        if data.payment_details is not None:
            if not admin:
                raise HTTPException(403, "Only administrators can configure initial payments.")
            from app.services.payment_service import PaymentService
            try:
                db.flush()
                PaymentService.create_initial(db, user, client.id, case.id, data.payment_details)
            except Exception:
                db.rollback()
                raise
        ClientService.commit(db)
        db.refresh(case)
        return case

    @classmethod
    def list(cls, db, user, client_id, page, page_size, search, status, archived):
        client = ClientService.get_visible(db, user, client_id, "cases.view")
        _, user_id, admin = ClientService.require_permission(user, "cases.view")
        items, total = CaseRepository.list(db, client, page, page_size, search, status, archived, None if admin else user_id)
        pages = (total + page_size - 1) // page_size
        return {"items": items, "pagination": {
            "page": page, "page_size": page_size, "total_records": total,
            "total_pages": pages, "has_next": page < pages, "has_previous": page > 1,
        }}

    @classmethod
    def update(cls, db, user, case_id, data):
        case, client = cls.get_visible(db, user, case_id, "cases.update", lock=True)
        cls.require_active(client)
        if case.is_archived:
            raise CodedHTTPException(409, "Restore the case before editing.", code=ErrorCode.CASE_ALREADY_ARCHIVED)
        changes = data.model_dump(exclude_unset=True)
        try:
            validate_dates(changes.get("filing_date", case.filing_date),
                           changes.get("next_hearing_date", case.next_hearing_date))
        except ValueError as exc:
            raise FieldValidationError(["body", "next_hearing_date"], "date_order") from exc
        template_fields = {"case_title", "case_number", "court_name", "filing_date", "next_hearing_date", "legal_category", "case_type"}
        if case.primary_template_version_id is not None:
            if any(key in changes and changes[key] != getattr(case, key) for key in {"legal_category", "case_type"}):
                raise HTTPException(409, "Template case classification cannot be changed.")
            if any(key in changes and changes[key] != getattr(case, key) for key in template_fields):
                case.template_completion_status = "draft"
                case.finalized_at = None
                case.finalized_by = None
        for key, value in changes.items():
            setattr(case, key, value)
        _, user_id, _ = ClientService.require_permission(user, "cases.update")
        case.updated_by = user_id
        ClientService.commit(db)
        db.refresh(case)
        return case

    @classmethod
    def set_archived(cls, db, user, case_id, archived):
        case, client = cls.get_visible(db, user, case_id, "cases.archive", lock=True)
        cls.require_active(client)
        if case.is_archived != archived:
            _, user_id, _ = ClientService.require_permission(user, "cases.archive")
            case.is_archived = archived
            case.archived_at = datetime.now(timezone.utc) if archived else None
            case.archived_by = user_id if archived else None
            case.updated_by = user_id
        ClientService.commit(db)
        db.refresh(case)
        return case

