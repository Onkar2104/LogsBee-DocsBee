"""Create an empty document in an authorized active case."""
from uuid import uuid4

from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.models.document import Document
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_template_languages import normalize_language


class CaseBlankDocument:
    @classmethod
    def create(cls, db, user, case_id, data):
        try:
            account_id, actor_id, _ = ClientService.require_permission(user, "cases.update")
            case, client = CaseService.get_visible(db, user, case_id, "cases.update", lock=True)
            CaseService.get_visible(db, user, case_id, "cases.view", lock=True)
            ClientService.get_visible(db, user, client.id, "clients.view", lock=True)
            CaseService.require_active(client)
            if case.is_archived:
                raise HTTPException(409, "Restore the case before creating documents.")
            try:
                language = normalize_language(data.language_code if data.language_code is not None else (case.document_language or "en"))
            except ValueError as exc:
                raise FieldValidationError(["body", "language_code"], "language_invalid") from exc
            document = Document(id=uuid4(), account_id=account_id, client_id=client.id,
                case_id=case.id, owner_user_id=actor_id, updated_by=actor_id,
                title=data.title, content="", formatting_mode="general",
                source_type="blank_case", document_language=language,
                is_primary_case_document=False, backup_status="not_backed_up")
            db.add(document)
            db.flush()
            document_id = document.id
            ClientService.commit(db)
            return document_id
        except Exception:
            db.rollback()
            raise
