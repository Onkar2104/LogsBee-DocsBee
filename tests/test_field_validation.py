"""Test the field-addressable API envelope without database dependencies."""
import unittest
from uuid import uuid4

import pytest
from app.api.routes import google_drive, transcriptions, legal_templates
from app.api.routes.payments import FeeAdjustmentCreate, ReminderSettingsRequest
from app.core.api_errors import ErrorCode, TemplateValidationError, install_api_errors
from app.schemas.payment import PaymentCreate, CreditAllocate, FeeCreate
from app.services.payment_schedule_service import PaymentScheduleService
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException
from pydantic import BaseModel, model_validator
from app.core.api_errors import FieldValidationError, handle_http_error, handle_validation_error
from app.schemas.validation import field_issue
from app.schemas.payment import AllocationCreate, InitialFee
from app.schemas.client import ClientCreate
from app.schemas.document import DocumentCreate

class TestFieldValidation(unittest.TestCase):
    def test_backend_schema_errors_and_nested_paths(self):
        class Payload(BaseModel):
            allocation: AllocationCreate

        app = FastAPI()
        app.add_exception_handler(HTTPException, handle_http_error)
        app.add_exception_handler(RequestValidationError, handle_validation_error)

        @app.post("/payment")
        def payment(data: Payload):
            return {"accepted": True}

        @app.post("/client")
        def client(data: ClientCreate):
            return {"accepted": True}

        @app.post("/document")
        def document(data: DocumentCreate):
            return {"accepted": True}

        @app.post("/fee")
        def fee(data: InitialFee):
            return {"accepted": True}

        @app.patch("/case")
        def case():
            raise FieldValidationError(["body", "next_hearing_date"], "date_order")

        with TestClient(app) as client:
            cases = [
                ("/payment", {"allocation":{"amount":"1"}}, ["body","allocation","fee_agreement_id"], "payment_target"),
                ("/client", {"first_name":" ", "last_name":"Smith", "phone_number":"9876543210"}, ["body","first_name"], "string_too_short"),
                ("/document", {"title":" "}, ["body","title"], "blank_required"),
                ("/fee", {"title":" ", "agreed_amount":"0", "payment_schedule":"once"}, ["body","title"], "blank_required"),
            ]
            for url, body, loc, kind in cases:
                response=client.post(url,json=body)
                self.assertEqual(response.status_code,422,response.text)
                self.assertEqual(response.json()["errors"][0]["loc"],loc)
                self.assertEqual(response.json()["errors"][0]["type"],kind)
                self.assertNotIn("input",response.json()["errors"][0])
            response=client.patch("/case")
            self.assertEqual(response.status_code,422)
            self.assertEqual(response.json()["errors"][0]["loc"],["body","next_hearing_date"])
            self.assertIn("cannot precede",response.json()["detail"])
            self.assertEqual(client.post("/document",json={"title":"Valid","content":""}).status_code,200)



@pytest.fixture
def direct():
    app = FastAPI()
    install_api_errors(app)

    for module in (google_drive, transcriptions):
        app.include_router(module.router)
        app.dependency_overrides[module.get_db] = lambda: None
        app.dependency_overrides[module.get_current_user] = lambda: object()

    @app.post("/fees")
    def fee(payload: FeeCreate):
        return {"rows": len(PaymentScheduleService.initial_rows(payload))}

    @app.post("/transactions")
    def payment(payload: PaymentCreate):
        return {"accepted": True}

    @app.get("/balance")
    def balance():
        raise FieldValidationError(["body", "allocations", 1, "amount"], "fee_balance",
                                   code=ErrorCode.INVALID_PAYMENT_AMOUNT)

    @app.post("/upload")
    def upload():
        raise FieldValidationError(["body", "file"], "file_format", status=415)

    @app.post("/template")
    def template():
        raise TemplateValidationError({"details.date": "private-token",
                                       "details.party": "Required field is missing"}, creating_case=True)

    with TestClient(app) as client:
        yield client


def test_dynamic_field_errors(direct):
    result = direct.post("/template")
    assert result.status_code == 422
    assert "private-token" not in result.text
    assert [item["loc"] for item in result.json()["errors"]] == [
        ["body", "template", "values", "details.date"],
        ["body", "template", "values", "details.party"],
    ]


def test_nested_batch_redaction(direct):
    payload = {"amount": "2.345", "payment_method": "unknown", "payment_date": None,
               "idempotency_key": "  ", "client_id": "private-token",
               "allocations": [{"expense_id": str(uuid4()), "amount": 0}, {}],
               "private_field": "secret"}
    response = direct.post("/transactions", json=payload)
    assert response.status_code == 422
    data = response.json()
    assert data["errors"] == data["detail"]
    assert {tuple(issue["loc"]) for issue in data["errors"]} >= {
        ("body", "amount"), ("body", "payment_method"), ("body", "payment_date"),
        ("body", "idempotency_key"), ("body", "client_id"),
        ("body", "allocations", 0, "amount"), ("body", "allocations", 1, "amount"),
    }
    assert all(text not in response.text for text in ("private-token", "private_field", "secret"))


@pytest.mark.parametrize("schedule, field", [
    ("monthly", "installment_amount"), ("once", "first_due_date"),
    ("custom", "custom_installments"), ("completion", "case_id"),
])
def test_fee_conditions(direct, schedule, field):
    response = direct.post("/fees", json={"title": "Fees", "client_id": str(uuid4()),
                                          "agreed_amount": 10, "payment_schedule": schedule})
    assert response.status_code == 422
    assert response.json()["errors"][0]["loc"] == ["body", field]


def test_optional_and_boundary(direct):
    response = direct.post("/fees", json={"title": "A" * 255, "client_id": str(uuid4()),
                                          "agreed_amount": "0", "payment_schedule": "flexible"})
    assert response.json() == {"rows": 0}
    assert ReminderSettingsRequest(day_offsets=[365, -365]).day_offsets == [-365, 365]


def test_service_codes(direct):
    response = direct.get("/balance")
    assert response.json()["code"] == "INVALID_PAYMENT_AMOUNT"
    assert response.json()["errors"][0]["loc"] == ["body", "allocations", 1, "amount"]
    response = direct.post("/upload")
    assert response.status_code == 415
    assert response.json()["errors"][0]["loc"] == ["body", "file"]


@pytest.mark.parametrize("schema, body, field", [
    (ReminderSettingsRequest, {"day_offsets": [0, 0]}, "day_offsets"),
    (ReminderSettingsRequest, {"day_offsets": [366]}, "day_offsets"),
    (FeeAdjustmentCreate, {"fee_agreement_id": uuid4(), "request_key": "abc",
                           "amount": 0, "reason": "test"}, "amount"),
    (CreditAllocate, {"request_key": "   ", "allocations": []}, "request_key"),
])
def test_field_location(schema, body, field):
    from pydantic import ValidationError
    with pytest.raises(ValidationError) as caught:
        schema.model_validate(body)
    assert caught.value.errors()[0]["loc"] == (field,)


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("url", ["/recordings/upload", "/transcriptions/"])
@pytest.mark.parametrize("mime, content, status", [
    ("text/plain", b"private-content", 415),
    ("audio/webm", b"", 400),
    ("audio/webm", b"12345", 413),
])
def test_audio_direct_upload(direct, monkeypatch, url, mime, content, status):
    monkeypatch.setattr(google_drive, "MAX_RECORDING_SIZE", 4)
    monkeypatch.setattr(transcriptions, "MAX_AUDIO_SIZE", 4)
    result = direct.post(url, files={"file": ("private-name", content, mime)})
    assert result.status_code == status
    assert result.json()["errors"][0]["loc"] == ["body", "file"]
    assert "private" not in result.text

def test_template_access_and_parameter_contract():
    app = FastAPI()
    install_api_errors(app)
    app.include_router(legal_templates.router)
    app.dependency_overrides[legal_templates.get_db] = lambda: None
    with TestClient(app) as direct:
        denied = direct.get("/templates")
        assert denied.status_code == 401
        assert denied.json()["errors"] == []
        app.dependency_overrides[legal_templates.get_current_user] = lambda: object()
        invalid = direct.get("/templates", params={"page": 0, "page_size": 101,
                                                   "search": "x" * 256, "template_kind": "unknown"})
        assert invalid.status_code == 422
        assert {tuple(issue["loc"]) for issue in invalid.json()["errors"]} == {
            ("query", key) for key in ("page", "page_size", "search", "template_kind")
        }
        bad_id = direct.get("/templates/private-token")
        assert bad_id.status_code == 422
        assert bad_id.json()["errors"][0]["loc"] == ["path", "template_id"]
        assert "private-token" not in bad_id.text


def test_case_refuses_duplicate_assignments():
    from app.schemas.case import CaseCreationRequest
    from pydantic import ValidationError
    lawyer = uuid4()
    with pytest.raises(ValidationError) as failure:
        CaseCreationRequest(case_title="Test", case_type="Civil", initial_lawyer_ids=[lawyer, lawyer])
    assert failure.value.errors()[0]["loc"] == ("initial_lawyer_ids",)


def test_nested_initial_payment_service_error(monkeypatch):
    from app.schemas.payment import InitialPaymentDetails
    from app.services.payment_service import PaymentService

    def reject(*args, **kwargs):
        raise FieldValidationError(["body", "first_due_date"], "due_required")

    monkeypatch.setattr(PaymentService, "create_fee", reject)
    payload = InitialPaymentDetails(fee={"title": "Fee", "payment_schedule": "once", "agreed_amount": 1})
    with pytest.raises(FieldValidationError) as failure:
        PaymentService.create_initial(None, None, uuid4(), None, payload)
    assert failure.value.issues[0].loc == ["body", "payment_details", "fee", "first_due_date"]
