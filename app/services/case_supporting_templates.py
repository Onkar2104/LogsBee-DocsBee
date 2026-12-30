"""Discover supporting templates only for an authorized active case."""
from app.core.api_errors import FieldValidationError
from fastapi import HTTPException

from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_languages import normalize_language
from app.services.legal_template_service import LegalTemplateService


class CaseSupportingTemplates:
    @classmethod
    def list(cls, db, user, case_id, *, page=1, page_size=10,
             language_code=None, template_scope=None, search=None):
        case, client = CaseService.get_visible(db, user, case_id, "cases.view")
        ClientService.get_visible(db, user, client.id, "clients.view")
        CaseService.require_active(client)
        if case.is_archived:
            raise HTTPException(409, "Restore the case before creating documents.")
        try:
            language = normalize_language(language_code if language_code is not None else (case.document_language or "en"))
        except ValueError as exc:
            raise FieldValidationError(["query", "language_code"], "language_invalid") from exc
        entry = resolve_case_template(case.legal_category, case.case_type) if case.legal_category else None
        if entry is None:
            return {"items": [], "pagination": {"page": page, "page_size": page_size,
                    "total_records": 0, "total_pages": 0, "has_next": False,
                    "has_previous": page > 1}}
        return LegalTemplateService.list_templates(
            db, user, page=page, page_size=page_size, search=search,
            legal_category=entry["legal_category"], case_type=entry["case_type"],
            template_kind="supporting", template_scope=template_scope,
            language_code=language, include_managed=False,
        )
