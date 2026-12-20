from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from app.schemas.case import CaseOutcomeUpdate


@pytest.mark.parametrize("outcome", ["won", "lost", "partial", "settled", "withdrawn", "dismissed"])
def test_decided_outcome_requires_date(outcome):
    with pytest.raises(ValidationError):
        CaseOutcomeUpdate(outcome=outcome)
    assert CaseOutcomeUpdate(outcome=outcome, outcome_date=date.today()).outcome == outcome


def test_pending_has_no_decision_date():
    assert CaseOutcomeUpdate(outcome="pending").outcome_date is None
    with pytest.raises(ValidationError):
        CaseOutcomeUpdate(outcome="pending", outcome_date=date.today())


def test_future_date_rejected():
    with pytest.raises(ValidationError):
        CaseOutcomeUpdate(outcome="won", outcome_date=date.today() + timedelta(days=1))


def test_invalid_outcome_rejected():
    with pytest.raises(ValidationError):
        CaseOutcomeUpdate(outcome="unknown")
