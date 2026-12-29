"""Test the field-addressable API envelope without database dependencies."""
import unittest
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

if __name__ == "__main__":
    unittest.main()
