from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes import preferences
from app.models.account_ai_preferences import AccountAiPreferences
from app.services.ai_processing_policy import require_ai_processing_enabled


def test_new_organization_preference_defaults_off(monkeypatch):
    account_id = uuid4()
    monkeypatch.setattr(preferences.ClientService, "require_permission", Mock(return_value=(account_id, uuid4(), False)))
    db = Mock()
    db.get.return_value = None
    assert preferences.get_ai_processing_preference(db=db, user=object()) == {"external_processing_enabled": False}


def test_only_organization_admin_can_enable_processing(monkeypatch):
    actor_id, account_id = uuid4(), uuid4()
    permission = Mock(return_value=(account_id, actor_id, False))
    monkeypatch.setattr(preferences.ClientService, "require_permission", permission)
    with pytest.raises(HTTPException) as exc:
        preferences.update_ai_processing_preference(
            {"external_processing_enabled": True}, db=Mock(), user=object())
    assert exc.value.status_code == 403


def test_admin_setting_is_upserted_and_actor_recorded(monkeypatch):
    actor_id, account_id = uuid4(), uuid4()
    monkeypatch.setattr(preferences.ClientService, "require_permission", Mock(return_value=(account_id, actor_id, True)))
    db = Mock()
    db.bind.dialect.name = "sqlite"
    db.get.return_value = SimpleNamespace(external_processing_enabled=True)
    result = preferences.update_ai_processing_preference(
        {"external_processing_enabled": True}, db=db, user=object())
    statement = db.execute.call_args.args[0]
    parameters = statement.compile().params
    assert parameters["account_id"] == account_id
    assert parameters["updated_by"] == actor_id
    assert parameters["external_processing_enabled"] is True
    assert result == {"external_processing_enabled": True}
    db.commit.assert_called_once()


def test_provider_policy_denies_missing_preference(monkeypatch):
    account_id = uuid4()
    monkeypatch.setattr(preferences.ClientService, "require_permission", Mock(return_value=(account_id, uuid4(), False)))
    db = Mock()
    db.get.return_value = None
    with pytest.raises(HTTPException) as exc:
        require_ai_processing_enabled(db, object())
    assert exc.value.status_code == 403
    assert "An organization administrator can enable it." in exc.value.detail


def test_provider_policy_allows_admin_opt_in(monkeypatch):
    account_id = uuid4()
    monkeypatch.setattr(preferences.ClientService, "require_permission", Mock(return_value=(account_id, uuid4(), False)))
    db = Mock()
    db.get.return_value = AccountAiPreferences(
        account_id=account_id, external_processing_enabled=True, updated_by=uuid4())
    assert require_ai_processing_enabled(db, object()) == account_id
