"""Authorized template discovery and deterministic system selection."""
from app.core.api_errors import FieldValidationError
from fastapi import HTTPException
from sqlalchemy import case, func, or_, select

from app.models.legal_template import LegalTemplate, LegalTemplateVersion
from app.repositories.legal_template_repository import LegalTemplateRepository as Repository
from app.services.legal_case_template_catalog import resolve_case_template
from app.services.legal_template_languages import normalize_language


class LegalTemplateService:
    @classmethod
    def list_templates(cls, db, user, *, page=1, page_size=10, search=None,
                       legal_category=None, case_type=None, template_kind=None,
                       template_scope=None, language_code=None, include_managed=False,
                       preferred_case_type=None):
        query = Repository.visible_query(user, include_managed=include_managed)
        if not 1 <= page <= 100000 or not 1 <= page_size <= 100:
            raise FieldValidationError(["query", "page" if not 1 <= page <= 100000 else "page_size"], "pagination_invalid")
        if template_kind not in (None, "primary", "supporting") or template_scope not in (None, "system", "custom"):
            key = "template_kind" if template_kind not in (None, "primary", "supporting") else "template_scope"
            raise FieldValidationError(["query", key], "template_filter")
        if search:
            if len(search) > 255:
                raise FieldValidationError(["query", "search"], "search_length")
            term = search.strip()
            query = query.where(or_(LegalTemplate.name.icontains(term, autoescape=True),
                                    LegalTemplate.legal_category.icontains(term, autoescape=True),
                                    LegalTemplate.case_type.icontains(term, autoescape=True)))
        if legal_category:
            query = query.where(LegalTemplate.legal_category == legal_category)
        if case_type:
            entry = resolve_case_template(legal_category, case_type) if legal_category else None
            query = query.where(LegalTemplate.case_type == (entry["case_type"] if entry else case_type))
        if template_kind:
            query = query.where(LegalTemplate.template_kind == template_kind)
        if template_scope:
            query = query.where(LegalTemplate.template_scope == template_scope)
        if language_code is not None:
            try:
                language = normalize_language(language_code)
            except ValueError as exc:
                raise FieldValidationError(["query", "language_code"], "language_invalid") from exc
            query = query.where(select(LegalTemplateVersion.id).where(
                LegalTemplateVersion.template_id == LegalTemplate.id,
                LegalTemplateVersion.language_code == language,
                Repository.usable_version_predicate(LegalTemplate.template_scope),
            ).correlate(LegalTemplate).exists())
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        ordering = ([case((LegalTemplate.case_type == preferred_case_type, 0), else_=1)]
                    if preferred_case_type else [])
        items = db.scalars(query.order_by(*ordering, LegalTemplate.created_at.desc(), LegalTemplate.id.desc())
                           .offset((page - 1) * page_size).limit(page_size)).all()
        pages = (total + page_size - 1) // page_size
        return {"items": items, "pagination": {"page": page, "page_size": page_size,
                "total_records": total, "total_pages": pages,
                "has_next": page < pages, "has_previous": page > 1}}

    @classmethod
    def select_default(cls, db, user, *, legal_category, case_type, language_code="en"):
        query = Repository.visible_query(user)
        entry = resolve_case_template(legal_category, case_type)
        if entry is None:
            raise HTTPException(404, "No system template for this case type.")
        try:
            language = normalize_language(language_code)
        except ValueError as exc:
            raise FieldValidationError(["query", "language_code"], "language_invalid") from exc
        template = db.scalar(query.where(
            LegalTemplate.template_scope == "system",
            LegalTemplate.template_kind == "primary",
            LegalTemplate.jurisdiction == entry["jurisdiction"],
            LegalTemplate.legal_category == entry["legal_category"],
            LegalTemplate.case_type == entry["case_type"],
        ))
        if template is None:
            raise HTTPException(404, "No published system template for this case type.")
        version = db.scalar(select(LegalTemplateVersion).join(
            LegalTemplate, LegalTemplate.id == LegalTemplateVersion.template_id
        ).where(
            LegalTemplate.id == template.id,
            LegalTemplate.status == "published",
            LegalTemplateVersion.language_code == language,
            Repository.approved_version_predicate(),
        ).order_by(LegalTemplateVersion.version_number.desc()).limit(1))
        if version is None:
            raise HTTPException(404, "No approved version in the requested language.")
        return {"template": template, "version": version}
