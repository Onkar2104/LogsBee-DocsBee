"""Exercise real ASGI handlers without a database connection or production settings."""
from unittest import TestCase
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator
from sqlalchemy.exc import SQLAlchemyError

from app.core.api_errors import (
    CodedHTTPException, ErrorCode, RequestIdMiddleware, install_api_errors, error_example,
    request_id_context,
)


class SecretInput(BaseModel):
    password: str

    @field_validator("password")
    @classmethod
    def reject(cls, value):
        raise ValueError("Rejected secret " + value)


def build_app():
    app = FastAPI(debug=True)
    install_api_errors(app)
    app.add_middleware(CORSMiddleware, allow_origins=["https://ui.example.test"],
                       allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-ID"])
    app.add_middleware(RequestIdMiddleware)

    @app.get("/success")
    def success():
        return {"original": True}

    @app.get("/correlation")
    def correlation():
        return {"observed": request_id_context.get()}

    @app.get("/empty", status_code=204)
    def empty():
        return Response(status_code=204)

    @app.get("/file")
    def file():
        return Response(b"sample", media_type="application/pdf")

    @app.get("/redirect")
    def redirect():
        return RedirectResponse("/success")

    @app.get("/auth")
    def auth():
        raise CodedHTTPException(
            401, "Invalid email or password", code=ErrorCode.INVALID_CREDENTIALS,
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.get("/cooldown")
    def cooldown():
        raise CodedHTTPException(
            429, "Please wait before requesting another OTP", code=ErrorCode.OTP_COOLDOWN_ACTIVE,
            headers={"Retry-After": "30"},
        )

    @app.get("/permission")
    def permission():
        raise HTTPException(400, {"unknown_permission_codes": ["clients.unknown"]})

    @app.get("/ready")
    def ready():
        raise HTTPException(503, {"status": "not_ready", "database": "unavailable"})

    @app.get("/upstream")
    def upstream():
        raise HTTPException(502, "password=NEVER_RETURN_THIS")

    @app.get("/database")
    def database():
        raise SQLAlchemyError("sensitive database parameters")

    @app.get("/unexpected")
    def unexpected():
        raise RuntimeError("NEVER_RETURN_THIS")

    @app.post("/validate")
    def validate(payload: SecretInput):
        return {"accepted": True}

    return app


class TestStandardizedApiErrors(TestCase):
    def setUp(self):
        self.client = TestClient(build_app())

    def tearDown(self):
        self.client.close()

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        body = response.json()
        self.assertEqual(body["success"], False)
        self.assertEqual(body["code"], code)
        self.assertIsNone(body["data"])
        self.assertEqual(body["request_id"], response.headers["x-request-id"])
        UUID(body["request_id"])
        self.assertIsInstance(body["message"], str)
        self.assertIsInstance(body["errors"], list)
        return body

    def test_success_redirect_and_file_unchanged(self):
        response = self.client.get("/success")
        self.assertEqual(response.json(), {"original": True})
        UUID(response.headers["x-request-id"])
        empty = self.client.get("/empty")
        self.assertEqual(empty.content, b"")
        UUID(empty.headers["x-request-id"])
        file = self.client.get("/file")
        self.assertEqual(file.content, b"sample")
        self.assertEqual(file.headers["content-type"], "application/pdf")
        redirect = self.client.get("/redirect", follow_redirects=False)
        self.assertEqual(redirect.status_code, 307)
        self.assertEqual(redirect.headers["location"], "/success")
        UUID(redirect.headers["x-request-id"])

    def test_correlation_preflight_and_invalid_id(self):
        supplied = "12345678-1234-4234-8234-123456789abc"
        response = self.client.get("/correlation", headers={"X-Request-ID": supplied})
        self.assertEqual(response.headers["x-request-id"], supplied)
        self.assertEqual(response.json()["observed"], supplied)
        generated = self.client.get("/success", headers={"X-Request-ID": "invalid"}).headers["x-request-id"]
        UUID(generated)
        self.assertNotEqual(generated, supplied)
        preflight = self.client.options("/success", headers={
            "Origin": "https://ui.example.test", "Access-Control-Request-Method": "GET",
        })
        self.assertEqual(preflight.status_code, 200)
        UUID(preflight.headers["x-request-id"])

    def test_auth_and_cooldown_preserve_headers(self):
        auth = self.client.get("/auth")
        body = self.assert_error(auth, 401, "INVALID_CREDENTIALS")
        self.assertEqual(body["detail"], "Invalid email or password")
        self.assertEqual(auth.headers["www-authenticate"], "Bearer")
        cooldown = self.client.get("/cooldown")
        self.assert_error(cooldown, 429, "OTP_COOLDOWN_ACTIVE")
        self.assertEqual(cooldown.headers["retry-after"], "30")

    def test_field_validation_does_not_echo_secrets(self):
        result = self.client.post("/validate", json={"password": "NEVER_RETURN_THIS"})
        body = self.assert_error(result, 422, "VALIDATION_ERROR")
        self.assertEqual(body["detail"], body["errors"])
        self.assertEqual(body["errors"][0]["loc"], ["body", "password"])
        self.assertNotIn("NEVER_RETURN_THIS", result.text)
        self.assertNotIn('"input"', result.text)
        self.assertNotIn('"ctx"', result.text)
        self.assertNotIn("Rejected secret", result.text)

    def test_structured_legacy_detail(self):
        permission = self.assert_error(self.client.get("/permission"), 400, "INVALID_REQUEST")
        self.assertEqual(permission["detail"], {"unknown_permission_codes": ["clients.unknown"]})
        readiness = self.assert_error(self.client.get("/ready"), 503, "SERVICE_UNAVAILABLE")
        self.assertEqual(readiness["detail"], {"status":"not_ready", "database":"unavailable"})

    def test_server_errors_are_safe_even_in_debug_and_have_cors(self):
        for path, status, code in [
            ("/unexpected", 500, "INTERNAL_ERROR"),
            ("/database", 503, "SERVICE_UNAVAILABLE"),
            ("/upstream", 502, "UPSTREAM_SERVICE_ERROR"),
        ]:
            result = self.client.get(path, headers={"Origin": "https://ui.example.test"})
            self.assert_error(result, status, code)
            self.assertEqual(result.headers["access-control-allow-origin"], "https://ui.example.test")
            self.assertIn("x-request-id", result.headers["access-control-expose-headers"].lower())
            self.assertNotIn("NEVER_RETURN_THIS", result.text)
            self.assertNotIn("sensitive database", result.text)

    def test_framework_errors_and_examples(self):
        self.assert_error(self.client.get("/missing"), 404, "NOT_FOUND")
        result = self.client.post("/success")
        self.assert_error(result, 405, "INVALID_REQUEST")
        self.assertIn("GET", result.headers["allow"])
        example = error_example(422, [{"loc": ["body", "amount"], "msg": "Field required", "type": "missing"}])
        self.assertEqual(example["detail"], example["errors"])
