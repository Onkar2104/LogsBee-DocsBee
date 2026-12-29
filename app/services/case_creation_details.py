"""Initial case details; caller owns the transaction and trusted template schema."""
from app.core.api_errors import TemplateValidationError
from fastapi import HTTPException
from sqlalchemy import select

from app.models.legal_template import CaseTemplateDetail
from app.schemas.legal_template_fields import TemplateFieldSchema
from app.services.case_service import CaseService
from app.services.client_service import ClientService
from app.services.legal_template_value_validation import validate_values


class CaseCreationDetails:
    @classmethod
    def save_initial(cls, db, user, case_id, field_schema, values):
        account_id, actor_id, _ = ClientService.require_permission(user, "cases.create")
        case, client = CaseService.get_visible(db, user, case_id, "cases.create", lock=True)
        CaseService.require_active(client)
        if case.is_archived or case.created_by != actor_id:
            raise HTTPException(409, "Initial details require an active case created by this user.")
        # This operation is only for a newly inserted case in the current transaction.
        # Existing case edits must use the cases.update workflow.
        if case not in db.info.get("new_template_cases", ()):
            raise HTTPException(409, "Initial details require a new case transaction.")
        schema = TemplateFieldSchema.model_validate(field_schema)
        fields = {f.key: f for f in schema.fields}
        if any(k not in fields or not k.startswith("details.") or fields[k].sensitive
               for k in values):
            raise HTTPException(422, "Unsupported initial case detail.")
        checked = validate_values(field_schema, values, partial=True)
        if not checked["valid"]:
            raise TemplateValidationError(checked["errors"], creating_case=True)
        existing = db.scalar(select(CaseTemplateDetail.id).where(
            CaseTemplateDetail.account_id == account_id,
            CaseTemplateDetail.client_id == client.id,
            CaseTemplateDetail.case_id == case.id).limit(1))
        if existing is not None:
            raise HTTPException(409, "Initial case details already exist.")
        keys = []
        for key in values:
            value = checked["values"][key]
            if value is not None:
                db.add(CaseTemplateDetail(account_id=account_id, client_id=client.id,
                    case_id=case.id, field_key=key, value_json=value, updated_by=actor_id))
                keys.append(key)
        db.flush()
        return sorted(keys)
