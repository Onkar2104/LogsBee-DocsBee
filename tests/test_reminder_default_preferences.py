from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.services import reminder_consent


@pytest.mark.parametrize("channel,email,archived,expected", [
    ("email", "client@example.com", False, True),
    ("email", None, False, False),
    ("email", "invalid", False, False),
    ("email", "client@example.com", True, False),
    ("whatsapp", "client@example.com", False, False),
])
def test_default_preference(monkeypatch, channel, email, archived, expected):
    client = SimpleNamespace(email=email, phone_number="9876543210",
                             is_archived=archived, created_at=datetime.now(timezone.utc))
    monkeypatch.setattr(reminder_consent, "latest_consent", lambda *args: None)
    state = reminder_consent.consent_state(MagicMock(), client, channel)
    assert state["granted"] is expected
    assert state["default_enabled"] is expected
    assert state["recorded_at"] is None
    assert state["effective_at"] == (client.created_at if expected else None)


@pytest.mark.parametrize("granted,recipient,expected", [
    (False, "client@example.com", False),
    (False, "old@example.com", False),
    (True, "client@example.com", True),
    (True, "old@example.com", False),
])
def test_explicit_preference_preserved(monkeypatch, granted, recipient, expected):
    now = datetime.now(timezone.utc)
    client = SimpleNamespace(email="client@example.com", is_archived=False, created_at=now)
    row = SimpleNamespace(granted=granted, recipient=recipient, created_at=now)
    monkeypatch.setattr(reminder_consent, "latest_consent", lambda *args: row)
    state = reminder_consent.consent_state(MagicMock(), client, "email")
    assert state["granted"] is expected
    assert state["default_enabled"] is False
    assert state["recorded_at"] == now
