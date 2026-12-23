from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api.routes import payments


@pytest.fixture
def context(monkeypatch):
    db = MagicMock()
    user = object()
    account_id = uuid4()
    monkeypatch.setattr(payments.PaymentAccessService, "require_admin",
                        lambda *args: (account_id, uuid4()))
    monkeypatch.setattr(payments, "expense_category_names",
                        lambda *args: ["Travel"])
    return db, user, account_id


def test_new_category_uses_returning_not_rowcount(context):
    db, user, account_id = context
    db.execute.return_value.rowcount = -1
    db.execute.return_value.scalar_one_or_none.return_value = "Dinner"
    result = payments.add_expense_category(
        payments.ExpenseCategoryCreate(name=" Dinner "), db, user)
    assert result == "Dinner"
    db.commit.assert_called_once()
    db.rollback.assert_not_called()
    stmt = db.execute.call_args.args[0]
    assert stmt.compile().params["account_id"] == account_id
    assert stmt.compile().params["normalized_name"] == "dinner"
    assert "RETURNING" in str(stmt)


def test_existing_category_is_reused(context):
    db, user, _ = context
    assert payments.add_expense_category(
        payments.ExpenseCategoryCreate(name=" TRAVEL "), db, user) == "Travel"
    db.execute.assert_not_called()


def test_concurrent_creation_reuses_existing_category(context):
    db, user, account_id = context
    db.execute.return_value.scalar_one_or_none.return_value = None
    db.query.return_value.filter_by.return_value.scalar.return_value = "Dinner"
    assert payments.add_expense_category(
        payments.ExpenseCategoryCreate(name="dinner"), db, user) == "Dinner"
    db.query.return_value.filter_by.assert_called_once_with(
        account_id=account_id, normalized_name="dinner")
    db.commit.assert_called_once()


def test_blank_category_rejected(context):
    db, user, _ = context
    with pytest.raises(HTTPException) as exc:
        payments.add_expense_category(
            payments.ExpenseCategoryCreate(name="   "), db, user)
    assert exc.value.status_code == 422
    db.execute.assert_not_called()
