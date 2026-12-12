"""Organization-level authorization for external AI processing."""
from fastapi import HTTPException

from app.models.account_ai_preferences import AccountAiPreferences
from app.services.client_service import ClientService


def require_ai_processing_enabled(db, user):
    account_id, _, _ = ClientService.require_permission(user, "documents.view")
    preference = db.get(AccountAiPreferences, account_id)
    if preference is None or not preference.external_processing_enabled:
        raise HTTPException(
            403,
            "External AI processing is disabled for this organization. An organization administrator can enable it.",
        )
    return account_id
