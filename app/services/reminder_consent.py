import re
from pydantic import TypeAdapter, EmailStr, ValidationError
from app.models.reminder_consent import ReminderConsent

def registered_recipient(client, channel):
    if channel == "email":
        try:
            return str(TypeAdapter(EmailStr).validate_python(client.email or ""))
        except ValidationError:
            return None
    phone = re.sub(r"[\s()-]", "", client.phone_number or "")
    if re.fullmatch(r"[6-9][0-9]{9}", phone):
        phone = "+91" + phone
    return phone if re.fullmatch(r"\+[1-9][0-9]{7,14}", phone) else None

def latest_consent(db, client, channel):
    return db.query(ReminderConsent).filter_by(account_id=client.account_id,client_id=client.id,channel=channel).order_by(ReminderConsent.created_at.desc(),ReminderConsent.id.desc()).first()

def consent_state(db, client, channel):
    row = latest_consent(db,client,channel)
    recipient = registered_recipient(client,channel)
    default_enabled = channel == "email" and row is None and bool(recipient) and not client.is_archived
    granted = default_enabled or bool(row and row.granted and recipient and row.recipient == recipient and not client.is_archived)
    return {"channel": channel, "recipient": recipient, "granted": granted,
            "recorded_at": row.created_at if row else None,
            "effective_at": row.created_at if row else client.created_at if default_enabled else None,
            "default_enabled": default_enabled,
            "contact_changed": bool(row and row.granted and row.recipient != recipient)}
