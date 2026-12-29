import uuid

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException
from sqlalchemy import or_, exists
from app.models.client import CaseAssignment

from app.models.document import Document, DocumentShare
from app.services.client_service import ClientService
from app.services.case_service import CaseService


class DocumentAssociationService:
    @staticmethod
    def validate(db, user, client_id, case_id, lock=False):
        if client_id is None:
            if case_id is not None:
                raise FieldValidationError(["body", "client_id"], "association_client_required")
            return
        client = ClientService.get_visible(db, user, client_id, "clients.view", lock=lock)
        if client.is_archived:
            raise HTTPException(409, "Cannot link documents to an archived client.")
        if case_id is not None:
            case, _ = CaseService.get_visible(db, user, case_id, "cases.view", lock=lock)
            if case.client_id != client.id:
                raise FieldValidationError(["body", "case_id"], "case_client_mismatch")
            if case.is_archived:
                raise HTTPException(409, "Cannot link documents to an archived case.")

    @staticmethod
    def can_manage(document, user):
        return document.owner_user_id == uuid.UUID(user.id) or bool(
            user.role and user.role.is_system_role and user.role.name.strip().lower() == "admin"
        )

    @classmethod
    def get(cls, db, user, document_id):
        from app.services.document_service import DocumentService
        document = DocumentService._get_visible_document(db, document_id, user)
        result = {"client_id": None, "case_id": None, "can_manage": cls.can_manage(document, user) and document.source_type == "regular", "association_hidden": False}
        if document.client_id is not None:
            try:
                ClientService.get_visible(db, user, document.client_id)
                result["client_id"] = document.client_id
                if document.case_id is not None:
                    CaseService.get_visible(db, user, document.case_id)
                    result["case_id"] = document.case_id
            except HTTPException as exc:
                if exc.status_code not in (403, 404):
                    raise
                result["association_hidden"] = True
        return result

    @classmethod
    def set(cls, db, user, document_id, data):
        from app.services.document_service import DocumentService
        document = DocumentService._get_visible_document(db, document_id, user)
        if not cls.can_manage(document, user):
            raise HTTPException(403, "Only the document owner or organization admin can change associations.")
        # Validate destination and serialize with client/case archive operations.
        cls.validate(db, user, data.client_id, data.case_id, lock=True)
        document = db.query(Document).filter(
            Document.id == document_id, Document.account_id == uuid.UUID(user.account_id),
            Document.is_deleted.is_(False),
        ).populate_existing().with_for_update().one_or_none()
        if document is None:
            raise HTTPException(404, "Document not found.")
        if not cls.can_manage(document, user):
            raise HTTPException(403, "Association management denied.")
        if document.is_primary_case_document:
            raise HTTPException(409, "Primary case document associations cannot be changed.")
        if document.source_type != "regular":
            raise HTTPException(409, "Generated case document associations cannot be changed.")
        document.client_id = data.client_id
        document.case_id = data.case_id
        document.updated_by = uuid.UUID(user.id)
        ClientService.commit(db)
        return {"client_id": data.client_id, "case_id": data.case_id, "can_manage": True}

    @classmethod
    def list(cls, db, user, client_id, case_id, page, page_size):
        client = ClientService.get_visible(db, user, client_id)
        account_id, user_id, admin = ClientService.require_permission(user, "clients.view")
        if case_id is not None:
            case, _ = CaseService.get_visible(db, user, case_id)
            if case.client_id != client.id:
                raise HTTPException(404, "Case not found.")
        query = db.query(Document).filter(
            Document.account_id == account_id, Document.client_id == client.id,
            Document.is_deleted.is_(False),
        )
        if case_id is not None:
            query = query.filter(Document.case_id == case_id)
        if not admin:
            if "cases.view" not in user.permission_codes:
                query = query.filter(Document.case_id.is_(None))
            else:
                query = query.filter(or_(Document.case_id.is_(None), exists().where(CaseAssignment.account_id == Document.account_id, CaseAssignment.client_id == Document.client_id, CaseAssignment.case_id == Document.case_id, CaseAssignment.user_id == user_id)))
            query = query.filter(or_(
                Document.owner_user_id == user_id,
                db.query(DocumentShare.id).filter(
                    DocumentShare.document_id == Document.id,
                    DocumentShare.shared_with_user_id == user_id,
                ).exists(),
            ))
        total = query.count()
        ordering = [Document.updated_at.desc(), Document.id.desc()]
        if case_id is not None:
            ordering.insert(0, Document.is_primary_case_document.desc())
        items = query.order_by(*ordering).offset(
            (page - 1) * page_size
        ).limit(page_size).all()
        pages = (total + page_size - 1) // page_size
        from app.schemas.document import LinkedDocumentResponse
        return {"items": [LinkedDocumentResponse.model_validate(item).model_copy(update={"can_delete": cls.can_manage(item, user) and not item.is_primary_case_document}) for item in items],
                "pagination": {"page": page, "page_size": page_size, "total_records": total,
                "total_pages": pages, "has_next": page < pages, "has_previous": page > 1}}
