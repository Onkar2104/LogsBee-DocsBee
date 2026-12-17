"""Check the actual app's OpenAPI without starting its lifespan or calling endpoints."""
import pytest
from fastapi.routing import APIRoute


@pytest.fixture(scope="module")
def spec():
    from main import app
    return app.openapi()


def response(spec, path, method, status):
    return spec["paths"][path][method]["responses"][str(status)]


def properties(spec, path, method, status):
    schema = response(spec, path, method, status)["content"]["application/json"]["schema"]
    return spec["components"]["schemas"][schema["$ref"].split("/")[-1]]["properties"]


def test_every_public_operation_has_a_success_contract(spec):
    count = 0
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            count += 1
            responses = operation["responses"]
            assert "500" in responses, (path, method)
            successes = [code for code in responses if code.startswith("2") or code == "307"]
            assert successes, (path, method)
            for code in successes:
                entry = responses[code]
                if code == "204":
                    assert "content" not in entry
                elif code == "307":
                    assert "Location" in entry["headers"]
                    assert "content" not in entry
                else:
                    assert any(media.get("schema") for media in entry["content"].values()), (path, method)
    assert count >= 172
    assert not any("/internal/" in path for path in spec["paths"])


def test_payment_amount_and_pagination_contracts(spec):
    fields = properties(spec, "/api/payments/transactions", "post", 201)
    assert fields["amount"]["type"] == "string"
    assert "format" in fields["id"] and fields["id"]["format"] == "uuid"
    history = properties(spec, "/api/payments/transactions", "get", 200)
    assert history["items"]["type"] == "array"
    assert "$ref" in history["pagination"]
    summary = properties(spec, "/api/payments/summary", "get", 200)
    assert summary["total_received"]["type"] == "string"
    assert "unallocated_credit" in summary


def test_errors_include_business_rule_and_validation_outcomes(spec):
    operation = spec["paths"]["/api/payments/transactions"]["post"]
    errors = operation["responses"]
    assert {"401", "403", "409", "422", "500", "502", "503"} <= errors.keys()
    validation = properties(spec, "/api/payments/transactions", "post", 422)
    assert {v["type"] for v in validation["detail"]["anyOf"]} == {"string", "array"}
    assert {"success", "code", "message", "detail", "errors", "request_id"} <= validation.keys()
    assert "text/plain" in errors["500"]["content"]
    assert "application/json" in errors["500"]["content"]


def test_download_redirect_and_queued_deletion_contracts(spec):
    binary = {
        ("/api/documents/{document_id}/export/docx", "post"):
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ("/api/payments/receipts/{receipt_id}/download", "get"): "application/pdf",
        ("/api/clients/{client_id}/files/{file_id}/download", "get"): "image/png",
        ("/api/recordings/{recording_id}/content", "get"): "audio/webm",
    }
    for (path, method), media in binary.items():
        content = response(spec, path, method, 200)["content"]
        assert "application/json" not in content
        assert content[media]["schema"] == {"type": "string", "format": "binary"}
    callback = spec["paths"]["/api/google-drive/callback"]["get"]["responses"]
    assert "200" not in callback
    assert "Location" in callback["307"]["headers"]
    deletion = spec["paths"]["/api/templates/{template_id}/permanent"]["delete"]["responses"]
    assert "content" not in deletion["204"]
    assert properties(spec, "/api/templates/{template_id}/permanent", "delete", 202)["status"]["const"] == "queued"


def test_case_versions_recordings_and_readiness(spec):
    assert "refresh_token" in properties(spec, "/api/cases/{case_id}/template-details", "get", 200)
    assert "storage_status" in properties(spec, "/api/documents/{document_id}/versions/{version_id}", "get", 200)
    recording = properties(spec, "/api/recordings/upload", "post", 201)
    assert len(recording["recording"]["anyOf"]) == 2
    ready_error = properties(spec, "/api/health/ready", "get", 503)
    assert "$ref" in ready_error["detail"]
    assert {"success", "code", "request_id"} <= ready_error.keys()


def test_documentation_does_not_enable_runtime_response_filtering():
    from app.api.routes import documents, payments, google_drive
    targets = (
        (documents.router, {"list_documents", "get_document_version"}),
        (payments.router, {"record_payment", "history"}),
        (google_drive.router, {"upload_recording"}),
    )
    for router, names in targets:
        found = {route.name: route for route in router.routes if isinstance(route, APIRoute) and route.name in names}
        assert set(found) == names
        assert all(route.response_model is None for route in found.values())
