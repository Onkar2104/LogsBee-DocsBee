"""Atomic database creation; external backup must run after commit."""
from app.core.api_errors import FieldValidationError
from datetime import datetime, timezone
from uuid import uuid4
from app.core.api_errors import TemplateValidationError
from fastapi import HTTPException

from app.models.client import ClientCase, CaseAssignment
from app.models.document import Document
from app.models.document_format_version import DocumentFormatVersion
from app.services.document_formatting_service import sanitize_editor_html
from app.schemas.case import CaseCreationResponse
from app.services.client_service import ClientService
from app.services.case_service import CaseService
from app.services.case_creation_preview import CaseCreationPreview
from app.services.case_creation_profile import CaseCreationProfile
from app.services.case_creation_details import CaseCreationDetails
from app.services.case_primary_document import CasePrimaryDocument
from app.services.case_template_selection import CaseTemplateSelectionService
from app.services.payment_service import PaymentService
from app.integrations.logsbee.client import logsbee_client


class AtomicCaseCreation:
    @classmethod
    def create(cls, db, user, client_id, data, access_token):
        try:
            account_id, actor_id, admin = ClientService.require_permission(user, "cases.create")
            client = ClientService.get_visible(db, user, client_id, "cases.create", lock=True)
            CaseService.require_active(client)
            if data.payment_details is not None and not admin:
                raise HTTPException(403, "Only administrators can configure initial payments.")
            targets = set(data.initial_lawyer_ids)
            if targets:
                ClientService.get_visible(db, user, client_id, "clients.assign", lock=True)
                for target in sorted(targets):
                    member = logsbee_client.get_member_summary(access_token, target)
                    if not member or member.get("account_id") != str(account_id) or member.get("id") != str(target):
                        raise HTTPException(404, "Lawyer not found in your organization.")
                    if member.get("can_view_clients") is not True or member.get("can_view_cases") is not True:
                        raise FieldValidationError(["body", "initial_lawyer_ids"], "lawyer_permissions")
            if data.draft is not None:
                ClientService.get_visible(db, user, client_id, "clients.view", lock=True)
                ClientService.require_permission(user, "cases.view")
            preview = None
            version = None
            if data.template is not None:
                ClientService.get_visible(db, user, client_id, "clients.view", lock=True)
                preview = CaseCreationPreview.prepare(db, user, client_id, data, lock=True)
                if preview["errors"]:
                    raise TemplateValidationError(preview["errors"], creating_case=True)
                if data.template.mode == "finalize" and not preview["ready_to_finalize"]:
                    raise TemplateValidationError(
                        {field["key"]: "Required field is missing" for field in preview["missing_required_fields"]},
                        creating_case=True,
                    )
                data = data.model_copy(update={"template": data.template.model_copy(update={
                    "template_id": preview["template_id"], "version_id": preview["version_id"]})})
                version = CaseTemplateSelectionService.resolve(db, user, data, lock=True)["version"]
                CaseCreationProfile.apply(db, user, client_id, version.field_schema, preview["profile_updates"])
            case = ClientCase(account_id=account_id, client_id=client.id, created_by=actor_id,
                              **data.legacy_case_data().model_dump(exclude={"payment_details"}))
            if version is not None:
                case.primary_template_version_id = version.id
                case.document_language = version.language_code
                case.template_completion_status = "draft"
            if data.draft is not None:
                case.document_language = data.draft.document_language
            db.add(case)
            db.flush()
            if not admin:
                targets.add(actor_id)
            for target in targets:
                db.add(CaseAssignment(account_id=account_id, client_id=client.id, case_id=case.id,
                                      user_id=target, assigned_by=actor_id))
            db.flush()
            document = None
            draft_version = None
            if version is not None:
                db.info["new_template_cases"] = {case}
                details = {k: v for k, v in preview["values"].items()
                           if k.startswith("details.") and v is not None}
                CaseCreationDetails.save_initial(db, user, case.id, version.field_schema, details)
                document = CasePrimaryDocument.create(db, user, case.id, data)
                if data.template.mode == "finalize":
                    case.template_completion_status = "finalized"
                    case.finalized_at = datetime.now(timezone.utc)
                    case.finalized_by = actor_id
            elif data.draft is not None:
                document = Document(
                    id=uuid4(), account_id=account_id, client_id=client.id,
                    case_id=case.id, owner_user_id=actor_id, updated_by=actor_id,
                    title=data.draft.title, content=data.draft.content,
                    formatting_mode="general", source_type="blank_case",
                    document_language=data.draft.document_language, is_primary_case_document=False,
                    backup_status="not_backed_up",
                )
                db.add(document)
                db.flush()
                if data.draft.formatted_content is not None:
                    html, plain = sanitize_editor_html(data.draft.formatted_content)
                    draft_version = DocumentFormatVersion(
                        document_id=document.id, version_number=1,
                        content_html=html,
                        content_json={"blocks": [{"type": "paragraph", "text": plain}]},
                        legal_metadata={"formatting_mode": "general", "source": "manual_save"},
                        created_by=actor_id,
                    )
                    db.add(draft_version)
                    db.flush()
                    document.active_format_version_id = draft_version.id
            if data.payment_details is not None:
                PaymentService.create_initial(db, user, client.id, case.id, data.payment_details)
            db.flush()
            result = CaseCreationResponse.model_validate(case).model_copy(update={
                "primary_document_id": document.id if version is not None and document else None,
                "draft_document_id": document.id if data.draft is not None and document else None,
                "draft_version_id": draft_version.id if draft_version is not None else None,
            })
            ClientService.commit(db)
            return result
        except Exception:
            db.rollback()
            raise
        finally:
            db.info.pop("new_template_cases", None)
