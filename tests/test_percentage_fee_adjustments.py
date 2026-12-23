from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes.payments import FeeAdjustmentCreate
from app.services.payment_service import PaymentService


@pytest.mark.parametrize("base,value,percentage,expected", [
    ("25000", "10", True, "2500"),
    ("25000", "-10", True, "-2500"),
    ("25000", "-2.5", True, "-625"),
    ("27500", "-10", True, "-2750"),
    ("25000", "1000", False, "1000"),
    ("25000", "-1000", False, "-1000"),
    ("1", "0.5", True, "0.01"),
    ("25000", "-100", True, "-25000"),
    ("25000", "150", True, "37500"),
])
def test_calculation(base, value, percentage, expected):
    assert PaymentService.calculate_adjustment(
        Decimal(base), Decimal(value), percentage
    ) == Decimal(expected)


@pytest.mark.parametrize("base,value", [
    ("25000", "-100.01"), ("0", "10"), ("1", "0.01"),
    ("25000", "0"), ("25000", "NaN"), ("25000", "Infinity"),
])
def test_invalid_percentage(base, value):
    with pytest.raises(HTTPException) as exc:
        PaymentService.calculate_adjustment(Decimal(base), Decimal(value), True)
    assert exc.value.status_code == 422


def test_legacy_request_defaults_to_fixed_amount():
    data = FeeAdjustmentCreate(fee_agreement_id=uuid4(), request_key="legacy",
                               amount="100.00", reason="Additional fee")
    assert data.percentage is False


def test_percentage_discount_request_limit():
    with pytest.raises(ValidationError):
        FeeAdjustmentCreate(fee_agreement_id=uuid4(), request_key="discount",
                            amount="-100.01", percentage=True, reason="Discount")
