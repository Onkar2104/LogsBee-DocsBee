import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from app.core.api_errors import FieldValidationError
from sqlalchemy.exc import IntegrityError

from app.integrations.logsbee.client import logsbee_client
from app.models.client import Client, ClientAssignment
from app.repositories.client_repository import ClientRepository


class ClientService:
    @staticmethod
    def require_permission(user, permission):
        if not user.account_id or not user.account or user.account.id != user.account_id or not user.account.is_active or user.account.is_deleted:
            raise HTTPException(403, "Active organization membership is required.")
        admin = bool(user.role and user.role.is_system_role and user.role.name.strip().lower() == "admin")
        if not admin and permission not in user.permission_codes:
            raise HTTPException(403, f"Permission denied. Required permission: {permission}")
        return uuid.UUID(user.account_id), uuid.UUID(user.id), admin

    @classmethod
    def get_visible(cls, db, user, client_id, permission="clients.view", lock=False):
        account_id, user_id, admin = cls.require_permission(user, permission)
        client = ClientRepository.get_visible(db, account_id, user_id, admin, client_id, lock)
        if client is None:
            raise HTTPException(404, "Client not found.")
        return client

    @staticmethod
    def commit(db):
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "uq_clients_account_phone":
                raise FieldValidationError(["body", "phone_number"], "phone_conflict", status=409) from exc
            raise

    @classmethod
    def create(cls, db, user, data):
        account_id, user_id, admin = cls.require_permission(user, "clients.create")
        client = Client(id=uuid.uuid4(), account_id=account_id, created_by=user_id, **data.model_dump(exclude={'payment_details'}))
        db.add(client)
        if not admin:
            # Flush parent first because these models have no ORM relationship.
            try:
                db.flush()
            except IntegrityError as exc:
                db.rollback()
                if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "uq_clients_account_phone":
                    raise FieldValidationError(["body", "phone_number"], "phone_conflict", status=409) from exc
                raise
            db.add(ClientAssignment(account_id=account_id, client_id=client.id, user_id=user_id, assigned_by=user_id))
        if data.payment_details is not None:
            if not admin:
                raise HTTPException(403, "Only administrators can configure initial payments.")
            from app.services.payment_service import PaymentService
            try:
                db.flush()
                PaymentService.create_initial(db, user, client.id, None, data.payment_details)
            except Exception:
                db.rollback()
                raise
        cls.commit(db)
        db.refresh(client)
        return client

    @classmethod
    def list(cls, db, user, page, page_size, search, archived):
        account_id, user_id, admin = cls.require_permission(user, "clients.view")
        items, total = ClientRepository.list_visible(db, account_id, user_id, admin, page, page_size, search, archived)
        pages = (total + page_size - 1) // page_size
        return {"items": items, "pagination": {"page": page, "page_size": page_size,
                "total_records": total, "total_pages": pages, "has_next": page < pages,
                "has_previous": page > 1}}

    @classmethod
    def update(cls, db, user, client_id, data):
        client = cls.get_visible(db, user, client_id, "clients.update", lock=True)
        if client.is_archived:
            raise HTTPException(409, "Restore the client before editing.")
        from app.services.reminder_consent import registered_recipient, latest_consent
        from app.models.reminder_consent import ReminderConsent
        previous = {channel:registered_recipient(client,channel) for channel in ("email","whatsapp")}
        for key, value in data.model_dump(exclude_unset=True).items():
            setattr(client, key, value)
        for channel, recipient in previous.items():
            if registered_recipient(client,channel) != recipient:
                consent = latest_consent(db,client,channel)
                if consent and consent.granted:
                    db.add(ReminderConsent(account_id=client.account_id,client_id=client.id,actor_id=uuid.UUID(user.id),channel=channel,granted=False,recipient=recipient,evidence="Automatically revoked after registered contact changed.",created_at=datetime.now(timezone.utc)))
        client.updated_by = uuid.UUID(user.id)
        cls.commit(db)
        db.refresh(client)
        return client

    @classmethod
    def set_archived(cls, db, user, client_id, archived):
        client = cls.get_visible(db, user, client_id, "clients.archive", lock=True)
        if client.is_archived != archived:
            client.is_archived = archived
            client.archived_at = datetime.now(timezone.utc) if archived else None
            client.archived_by = uuid.UUID(user.id) if archived else None
            client.updated_by = uuid.UUID(user.id)
        cls.commit(db)
        db.refresh(client)
        return client


    @classmethod
    def list_assignments(cls, db, user, client_id, page, page_size):
        client = cls.get_visible(db, user, client_id, "clients.assign")
        items, total = ClientRepository.list_assignments(db, client, page, page_size)
        pages = (total + page_size - 1) // page_size
        return {"items": items, "pagination": {
            "page": page, "page_size": page_size, "total_records": total,
            "total_pages": pages, "has_next": page < pages, "has_previous": page > 1,
        }}

    @classmethod
    def assign_user(cls, db, user, client_id, target_user_id, access_token):
        # Check access before contacting the identity service.
        cls.get_visible(db, user, client_id, "clients.assign")
        # Acquire the parent lock before checking recipient membership.
        client = cls.get_visible(db, user, client_id, "clients.assign", lock=True)
        logsbee_client.verify_same_account_member(access_token, target_user_id)
        if client.is_archived:
            raise HTTPException(409, "Restore the client before assigning users.")
        if ClientRepository.get_assignment(db, client, target_user_id):
            raise FieldValidationError(["body", "user_id"], "employee_assignment_exists", status=409)
        assignment = ClientAssignment(
            account_id=client.account_id, client_id=client.id,
            user_id=target_user_id, assigned_by=uuid.UUID(user.id),
        )
        db.add(assignment)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "uq_client_assignment_user":
                raise FieldValidationError(["body", "user_id"], "employee_assignment_exists", status=409) from exc
            raise
        db.refresh(assignment)
        return assignment

    @classmethod
    def remove_assignment(cls, db, user, client_id, target_user_id):
        client = cls.get_visible(db, user, client_id, "clients.assign", lock=True)
        assignment = ClientRepository.get_assignment(db, client, target_user_id)
        if assignment is None:
            raise HTTPException(404, "Client assignment not found.")
        # Do not require current membership: stale assignments must be removable.
        db.delete(assignment)
        cls.commit(db)
