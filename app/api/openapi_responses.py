"""OpenAPI metadata aligned with standardized runtime error handlers."""
from http import HTTPStatus
from app.core.api_errors import documented_error, error_example

ERRORS = {
    400: "The request cannot be processed.",
    401: "Sign in or refresh the access token.",
    403: "The user does not have the required permission.",
    404: "The requested resource was not found or is not accessible.",
    409: "The current resource state conflicts with the request.",
    410: "The requested content has expired.",
    413: "The uploaded file exceeds the supported size.",
    415: "The uploaded media type is unsupported.",
    422: "Request validation or a business rule failed.",
    429: "Too many requests. Retry later.",
    500: "An unexpected server error occurred.",
    502: "An upstream service could not complete the request.",
    503: "A required service is temporarily unavailable.",
    504: "An upstream service timed out.",
}


def api_responses(*codes: int, success=None, success_status: int = 200,
                  binary: tuple[str, ...] = (), redirect: bool = False,
                  extra: dict | None = None) -> dict:
    """Attach models to OpenAPI without enabling response_model filtering."""
    responses = {}
    for code in sorted(set(codes)):
        responses[code] = documented_error(code, ERRORS.get(code, HTTPStatus(code).phrase))
    if 422 in responses:
        responses[422]["content"]["application/json"] = {"examples": {
            "business_rule": {"value": error_example(422, "The supplied value is not permitted.")},
            "invalid_field": {"value": error_example(422, [
                {"loc": ["body", "field"], "msg": "Field required", "type": "missing"}
            ])},
            "nested_fields": {"value": error_example(422, [
                {"loc": ["body", "allocations", 0, "amount"], "msg": "Enter a valid amount", "type": "decimal_parsing"},
                {"loc": ["body", "payment_date"], "msg": "Enter a valid date", "type": "date_parsing"},
            ])},
        }}
    if 500 in responses:
        responses[500]["content"]["text/plain"] = {
            "schema": {"type": "string"}, "example": "Internal Server Error"
        }
    if success is not None:
        responses[success_status] = {
            "model": success, "description": HTTPStatus(success_status).phrase
        }
    if binary:
        responses[success_status] = {
            "description": "File content",
            "content": {media: {"schema": {"type": "string", "format": "binary"}} for media in binary},
            "headers": {"Content-Disposition": {"schema": {"type": "string"}}},
        }
    if redirect:
        responses[307] = {
            "description": "Redirect to the application after Google authorization",
            "headers": {"Location": {"schema": {"type": "string", "format": "uri"}}},
        }
    responses.update(extra or {})
    for entry in responses.values():
        entry.setdefault("headers", {}).setdefault("X-Request-ID", {"schema": {"type": "string", "format": "uuid"}})
    return responses
