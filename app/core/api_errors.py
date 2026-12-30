"""Runtime API error contracts and request correlation.

Success bodies are not touched. Legacy detail/error fields remain available.
"""
import logging
import re
from contextvars import ContextVar
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

logger = logging.getLogger("api.responses")
request_id_context: ContextVar[str | None] = ContextVar("request_id", default=None)


class ErrorCode(StrEnum):
    INVALID_REQUEST = "INVALID_REQUEST"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    RESOURCE_EXPIRED = "RESOURCE_EXPIRED"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    UPSTREAM_SERVICE_ERROR = "UPSTREAM_SERVICE_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    EMAIL_NOT_VERIFIED = "EMAIL_NOT_VERIFIED"
    INVALID_OTP = "INVALID_OTP"
    OTP_EXPIRED = "OTP_EXPIRED"
    OTP_COOLDOWN_ACTIVE = "OTP_COOLDOWN_ACTIVE"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    INCORRECT_CURRENT_PASSWORD = "INCORRECT_CURRENT_PASSWORD"
    DRIVE_NOT_CONNECTED = "DRIVE_NOT_CONNECTED"
    GOOGLE_DRIVE_REAUTH_REQUIRED = "GOOGLE_DRIVE_REAUTH_REQUIRED"
    DOCUMENT_CONTENT_EXPIRED = "DOCUMENT_CONTENT_EXPIRED"
    CASE_ALREADY_ARCHIVED = "CASE_ALREADY_ARCHIVED"
    PAYMENT_ALREADY_RECORDED = "PAYMENT_ALREADY_RECORDED"
    INVALID_PAYMENT_AMOUNT = "INVALID_PAYMENT_AMOUNT"
    TEMPLATE_CONTENT_UNAVAILABLE = "TEMPLATE_CONTENT_UNAVAILABLE"
    DOCUMENT_EDIT_CONFLICT = "DOCUMENT_EDIT_CONFLICT"


STATUS_CODES = {
    400: ErrorCode.INVALID_REQUEST,
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.INVALID_REQUEST,
    408: ErrorCode.UPSTREAM_TIMEOUT,
    409: ErrorCode.CONFLICT,
    410: ErrorCode.RESOURCE_EXPIRED,
    413: ErrorCode.FILE_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMIT_EXCEEDED,
    500: ErrorCode.INTERNAL_ERROR,
    502: ErrorCode.UPSTREAM_SERVICE_ERROR,
    503: ErrorCode.SERVICE_UNAVAILABLE,
    504: ErrorCode.UPSTREAM_TIMEOUT,
}

MESSAGES = {
    ErrorCode.INVALID_REQUEST: "Please check the submitted information.",
    ErrorCode.UNAUTHORIZED: "Please sign in to continue.",
    ErrorCode.FORBIDDEN: "You do not have permission to perform this action.",
    ErrorCode.NOT_FOUND: "The requested item could not be found.",
    ErrorCode.CONFLICT: "This request conflicts with existing information.",
    ErrorCode.RESOURCE_EXPIRED: "This resource is no longer available.",
    ErrorCode.FILE_TOO_LARGE: "Please select a smaller file.",
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: "This file type is not supported.",
    ErrorCode.VALIDATION_ERROR: "Please check the highlighted fields.",
    ErrorCode.RATE_LIMIT_EXCEEDED: "Too many attempts. Please wait and try again.",
    ErrorCode.INTERNAL_ERROR: "Something went wrong. Please try again.",
    ErrorCode.UPSTREAM_SERVICE_ERROR: "A required service is temporarily unavailable.",
    ErrorCode.SERVICE_UNAVAILABLE: "The service is temporarily unavailable.",
    ErrorCode.UPSTREAM_TIMEOUT: "The request took too long to complete.",
    ErrorCode.INVALID_CREDENTIALS: "Incorrect email address or password.",
    ErrorCode.EMAIL_NOT_VERIFIED: "Please verify your email address first.",
    ErrorCode.INVALID_OTP: "Enter a valid verification code or request a new one.",
    ErrorCode.OTP_EXPIRED: "The verification code has expired. Request a new code.",
    ErrorCode.OTP_COOLDOWN_ACTIVE: "Please wait before requesting another verification code.",
    ErrorCode.SESSION_EXPIRED: "Your session may have expired. Please sign in again.",
    ErrorCode.INCORRECT_CURRENT_PASSWORD: "Current password is incorrect.",
    ErrorCode.GOOGLE_DRIVE_REAUTH_REQUIRED: "Your Google Drive authorization has expired. Please reconnect Google Drive.",
    ErrorCode.DRIVE_NOT_CONNECTED: "Connect or reconnect Google Drive and try again.",
    ErrorCode.DOCUMENT_CONTENT_EXPIRED: "The document content has expired.",
    ErrorCode.CASE_ALREADY_ARCHIVED: "Restore the case before making changes.",
    ErrorCode.PAYMENT_ALREADY_RECORDED: "This payment has already been recorded. Check payment history.",
    ErrorCode.INVALID_PAYMENT_AMOUNT: "Check the entered payment amount and allocations.",
    ErrorCode.TEMPLATE_CONTENT_UNAVAILABLE: "The selected template content is unavailable.",
    ErrorCode.DOCUMENT_EDIT_CONFLICT: "The document has changed. Reload it before retrying.",
}


class ValidationIssue(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class UnknownPermissionsDetail(BaseModel):
    unknown_permission_codes: list[str]


class ReadinessDetail(BaseModel):
    status: Literal["not_ready"]
    database: Literal["unavailable"]


class ApiError(BaseModel):
    success: Literal[False] = False
    code: ErrorCode
    message: str
    data: None = None
    detail: str | UnknownPermissionsDetail | ReadinessDetail | list[ValidationIssue]
    errors: list[ValidationIssue] = Field(default_factory=list)
    request_id: UUID


class ValidationErrorResponse(ApiError):
    detail: str | list[ValidationIssue]


class RateLimitResponse(ApiError):
    detail: str
    error: str | None = None


class ReadinessErrorResponse(ApiError):
    detail: ReadinessDetail


class FieldValidationError(HTTPException):
    """A business-rule rejection with a safe, machine-readable field location."""

    def __init__(self, loc: list[str | int], kind: str, *,
                 code: ErrorCode | None = None, status: int = 422):
        self.code = code or STATUS_CODES[status]
        issue = _safe_issue({"loc": loc, "type": kind})
        self.issues = [issue]
        super().__init__(status_code=status, detail=issue.msg)

    def prepend_body(self, *fields: str):
        for issue in self.issues:
            if issue.loc[:1] == ["body"]:
                issue.loc[1:1] = fields


class TemplateValidationError(FieldValidationError):
    """Accept only issues keyed by the validated template schema."""

    def __init__(self, errors: dict, *, creating_case: bool = False):
        super().__init__(["body", "values"], "template_invalid")
        prefix = ["body", "template", "values"] if creating_case else ["body", "values"]
        self.issues = [
            _safe_issue({"loc": [*prefix, key], "type": "missing" if reason == "Required field is missing"
                         else "template_invalid"})
            for key, reason in errors.items()
        ]


class CodedHTTPException(HTTPException):
    """Explicit business error code; the existing HTTP status and detail remain."""
    def __init__(self, status_code: int, detail: str, *, code: ErrorCode, headers=None):
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code


# Keep existing deliberate 4xx text for old clients, but suppress obvious
# diagnostics, credentials, control characters and untrusted URLs.
_UNSAFE_DETAIL = re.compile(
    r"(?i)traceback|stack trace|sqlalchemy|psycopg|https?://|"
    r"(?:postgres(?:ql)?|mysql|sqlite)[:+]|bearer\s+[A-Za-z0-9._-]{20,}|"
    r"(?:password|secret|api[_ -]?key|access[_ -]?token|refresh[_ -]?token)\s*[:=]|"
    r"\b(?:SELECT|INSERT INTO|UPDATE|DELETE FROM)\b.+\b(?:FROM|WHERE|SET|VALUES)\b|"
    r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
)
_SAFE_PERMISSION = re.compile(r"[a-zA-Z0-9_.:-]{1,100}\Z")
_DETAIL_KEY = re.compile(r"details\.[a-z][a-z0-9_]{0,79}\Z")
_SAFE_LOC = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,79}\Z")


def safe_detail(value, default: str):
    if isinstance(value, str):
        if (value and len(value) <= 500 and not any(ord(c) < 32 or c in "<>" for c in value)
                and not _UNSAFE_DETAIL.search(value)):
            return value
    if isinstance(value, dict):
        if value == {"status": "not_ready", "database": "unavailable"}:
            return ReadinessDetail(**value)
        codes = value.get("unknown_permission_codes")
        if isinstance(codes, list) and len(codes) <= 100:
            return UnknownPermissionsDetail(
                unknown_permission_codes=[c for c in codes if isinstance(c, str) and _SAFE_PERMISSION.fullmatch(c)]
            )
    return default


def _request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    if not value:
        value = str(uuid4())
        request.state.request_id = value
    return value


def _response(request: Request, status: int, code: ErrorCode, detail, *,
              issues=None, headers=None, legacy_rate=None):
    default = MESSAGES[code]
    message = default
    if status < 500 and isinstance(detail, str) and code == STATUS_CODES.get(status):
        message = detail
    payload = ApiError(code=code, message=message, detail=detail,
                       errors=issues or [], request_id=_request_id(request)).model_dump(mode="json")
    if legacy_rate is not None:
        payload["error"] = legacy_rate
    response_headers = {k: v for k, v in (headers or {}).items()
                        if k.lower() not in {"content-length", "content-type", "x-request-id"}}
    if status == 401 and not any(k.lower() == "www-authenticate" for k in response_headers):
        response_headers["WWW-Authenticate"] = "Bearer"
    response_headers["X-Request-ID"] = _request_id(request)
    return JSONResponse(status_code=status, content=payload, headers=response_headers)


async def handle_http_error(request: Request, exc: StarletteHTTPException):
    status = exc.status_code
    if status < 400:
        # Preserve unusual non-error exceptions, such as redirect responses.
        from fastapi.exception_handlers import http_exception_handler
        return await http_exception_handler(request, exc)
    code = exc.code if isinstance(exc, CodedHTTPException) else STATUS_CODES.get(
        status, ErrorCode.INTERNAL_ERROR if status >= 500 else ErrorCode.INVALID_REQUEST)
    default = MESSAGES[code]
    if isinstance(exc, FieldValidationError):
        return _response(request, status, exc.code, exc.detail,
                         issues=exc.issues, headers=exc.headers)
    if status >= 500:
        detail = default
        if exc.detail == {"status": "not_ready", "database": "unavailable"}:
            detail = ReadinessDetail(**exc.detail)
    else:
        detail = safe_detail(exc.detail, default)
    return _response(request, status, code, detail, headers=exc.headers)


def _safe_issue(raw: dict) -> ValidationIssue:
    kind = str(raw.get("type", "validation_error"))
    if not _SAFE_LOC.fullmatch(kind):
        kind = "validation_error"
    # A declared details key can include 80 characters after the namespace.
    loc = [
        part if isinstance(part, int) or (
            isinstance(part, str) and (_SAFE_LOC.fullmatch(part) or _DETAIL_KEY.fullmatch(part))
        ) else "field"
        for part in raw.get("loc", ())[:20]
    ]
    if kind == "extra_forbidden" and loc:
        loc[-1] = "field"
    # Custom validator text/context may embed rejected passwords, OTPs or HTML.
    # Only use fixed messages; never serialize input, ctx, url or exc.body.
    messages = {
        "missing": "Field required",
        "case_record_value": "Update this value in the case or client form.",
        "pagination_invalid": "Invalid pagination.",
        "template_filter": "Invalid template filter.",
        "search_length": "Search exceeds maximum length.",
        "version_language": "Create a new version for a different language.",
        "template_case_mismatch": "Template does not match the case type.",
        "phone_conflict": "A client with this phone number already exists in your organization.",
        "employee_assignment_exists": "User is already assigned to this client.",
        "template_case_type": "Unsupported legal category or case type.",
        "primary_document_type": "Primary document type must match the case type.",
        "supporting_document_type": "Unsupported supporting document type.",
        "audio_header": "The audio content does not match the selected format.",
        "file_header": "The supporting file does not match its media type.",
        "language_blank": "Select a language or omit this option.",
        "audio_provider": "Check the transcription provider configuration.",
        "audio_processing": "Could not transcribe this audio. Check the selected provider setup and try a clearer recording.",

        "metadata_invalid": "Select a valid document format, jurisdiction, category and document type.",
        "language_invalid": "Invalid language code",
        "template_values": "Check the values against the template fields.",
        "template_content": "Check the template content and field definitions.",

        "recording_empty": "The recording file is empty.",
        "recording_size": "Recording files must be 25 MB or smaller.",
        "recording_format": "Unsupported audio format.",
        "html_type": "Formatted content must be HTML text.",
        "legal_detail_key": "A legal draft detail field is invalid.",
        "legal_detail_text": "Each legal draft detail must be text up to 2,000 characters.",
        "html_validation": "Formatted content could not be validated. Please try again.",
        "html_required": "A valid formatted document is required.",

        "null_preference": "Preference values cannot be null.",
        "template_invalid": "Check the template field value.",
        "employee_same": "Select another employee.",
        "employee_ineligible": "Recipient must be active with client and case viewing permissions.",
        "lawyer_permissions": "Lawyer requires clients.view and cases.view permissions.",
        "association_client_required": "Select a client before selecting a case.",
        "case_client_mismatch": "Case does not belong to the selected client.",
        "create_case_invalid": "New case requires a client and legal document without an existing case.",
        "undeclared_fields": "Undeclared input fields.",
        "protected_field": "Use the protected field or case update workflow.",
        "occupation_length": "Occupation exceeds maximum length.",
        "birth_future": "Date of birth cannot be in the future.",
        "confirmation_schema_required": "No-fields confirmation requires a field schema.",
        "no_fields_required": "Explicit no-fields confirmation is required.",
        "no_fields_conflict": "No-fields confirmation cannot include configured fields.",
        "schema_invalid": "Invalid template field schema.",
        "adjustment_invalid": "Adjustment must be finite and nonzero.",
        "adjustment_balance": "Adjusted fee is outside permitted balance.",
        "discount_limit": "Percentage discount cannot exceed 100%.",
        "adjustment_rounding": "Percentage adjustment rounds to zero.",
        "cap_below_charges": "Revised cap cannot be below completed hearing charges.",
        "base_below_allocations": "Revised base must remain positive and cover existing allocations.",
        "waiver_schedule": "Full waiver of a dated agreement requires a schedule cancellation workflow.",
        "adjustment_installments": "Reduction exceeds amendable future installments.",
        "content_type": "Document content must be HTML text.",
        "legal_mode_required": "Legal drafting preflight requires a legal document.",
        "drafting_type": "The drafting_mode option must be true or false.",
        "document_mode_invalid": "Choose either AI drafting or formatting-only mode.",
        "document_type_required": "Select a legal document type before using legal drafting mode.",
        "legal_details_type": "Legal draft details must be provided as an object.",
        "legal_details_limit": "Too many legal draft details were provided.",

        "schedule_case": "This schedule requires a case.",
        "installment_required": "A positive installment amount is required.",
        "due_required": "A first due date is required.",
        "installment_total": "Custom installments must equal agreed fees.",
        "custom_schedule": "Custom installments require custom schedule.",
        "installment_limit": "Maximum 600 monthly installments.",
        "installment_range": "Installment date out of range.",
        "future_payment": "Payment date cannot be in the future.",
        "future_expense": "Expense date cannot be in the future.",
        "allocation_mode": "Choose automatic or manual allocation, not both.",
        "allocation_total": "Allocations exceed payment amount.",
        "allocation_duplicate": "Duplicate allocation target.",
        "allocation_billable": "Expense is not billable.",
        "expense_balance": "Allocation exceeds remaining expense.",
        "fee_balance": "Allocation exceeds remaining fee.",
        "credit_balance": "Allocation exceeds available credit.",
        "decimal_whole_digits": "Amount is too large",
        "date_type": "Enter a valid date",
        "string_pattern_mismatch": "Check the required format.",
        "adjustment_zero": "Adjustment cannot be zero.",
        "discount_range": "Percentage discount cannot exceed 100%.",
        "reminder_offsets": "Offsets must be unique and between -365 and 365.",
        "list_type": "Enter a list.",
        "bool_parsing": "Select yes or no.",
        "too_long": "Too many items.",
        "too_short": "Add the required items.",

        "blank_required": "Field required",
        "string_type": "Enter text",
        "uuid_parsing": "Select a valid record",
        "uuid_type": "Select a valid record",
        "greater_than": "Enter a value above the minimum",
        "greater_than_equal": "Enter a value at or above the minimum",
        "less_than": "Enter a value below the maximum",
        "less_than_equal": "Enter a value at or below the maximum",
        "decimal_max_places": "Enter an amount with no more than two decimal places",
        "decimal_max_digits": "Amount is too large",
        "date_order": "Next hearing date cannot precede filing date.",
        "template_category_required": "Legal category is required for template-based creation.",
        "template_or_draft": "Select either a template or a draft, not both.",
        "template_id_required": "Select a template before selecting a version.",
        "duplicate_lawyers": "Duplicate lawyer assignments are not allowed.",
        "draft_verification_required": "Verify the formatted draft before creating the case.",
        "draft_verification_without_content": "No formatted draft content was provided.",
        "outcome_date_required": "Decision date is required for non-pending outcomes only.",
        "outcome_future_date": "Decision date cannot be in the future.",
        "payment_target": "Select exactly one fee or expense.",
        "payment_details_required": "Enter legal fees or an initial payment.",
        "phone_invalid": "Enter a valid phone number.",
        "email_invalid": "Enter a valid email address.",
        "draft_content_invalid": "Draft content is empty or invalid.",
        "review_notes_required": "Rejection requires review notes",
        "field_schema_required": "No-fields confirmation requires a field schema.",
        "confirm_no_fields_required": "Explicit no-fields confirmation is required.",
        "confirm_no_fields_conflict": "No-fields confirmation cannot include configured fields.",
        "case_selection_invalid": "Select an active case belonging to this client.",
        "string_too_short": "Value is too short",
        "string_too_long": "Value is too long",
        "int_parsing": "Enter a valid integer",
        "float_parsing": "Enter a valid number",
        "decimal_parsing": "Enter a valid amount",
        "date_from_datetime_parsing": "Enter a valid date",
        "date_parsing": "Enter a valid date",
        "literal_error": "Select a supported value",
        "extra_forbidden": "Unexpected field",
        "evidence_required": "Record the reason for the reminder preference change.",
        "category_required": "Enter a category name.",
        "fee_filter": "All fees mode is only available for fee agreements.",
        "file_size": "File must be nonempty and at most 25 MB.",
        "file_format": "Only PDF, JPEG and PNG are currently supported.",
        "audio_format": "Unsupported audio format.",
        "audio_empty": "The uploaded audio file is empty.",
        "audio_size": "Audio files must be 25 MB or smaller.",
        "json_invalid": "Invalid JSON",
    }
    return ValidationIssue(type=kind, loc=loc, msg=messages.get(kind, "Invalid value"))


async def handle_validation_error(request: Request, exc: RequestValidationError):
    issues = [_safe_issue(raw) for raw in exc.errors()]
    return _response(request, 422, ErrorCode.VALIDATION_ERROR, issues, issues=issues)


async def handle_database_error(request: Request, exc: Exception):
    # Neither SQL nor bound parameters are logged or returned.
    logger.warning("database_error request_id=%s type=%s", _request_id(request), type(exc).__name__)
    return _response(request, 503, ErrorCode.SERVICE_UNAVAILABLE,
                     MESSAGES[ErrorCode.SERVICE_UNAVAILABLE])


async def handle_rate_limit_error(request: Request, exc: Exception):
    # Preserve SlowAPI's limit bookkeeping, legacy error key and generated headers.
    import json
    from slowapi import _rate_limit_exceeded_handler
    original = _rate_limit_exceeded_handler(request, exc)
    default = MESSAGES[ErrorCode.RATE_LIMIT_EXCEEDED]
    legacy = safe_detail(json.loads(original.body).get("error"), default)
    if not isinstance(legacy, str):
        legacy = default
    return _response(request, 429, ErrorCode.RATE_LIMIT_EXCEEDED, default,
                     headers=original.headers, legacy_rate=legacy)


class SafeUnhandledErrorsMiddleware:
    """Inside CORS, replace unhandled failures before response start only."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as exc:
            if started:
                raise
            request = Request(scope)
            logger.error("unhandled_error request_id=%s type=%s", _request_id(request), type(exc).__name__)
            response = _response(request, 500, ErrorCode.INTERNAL_ERROR, MESSAGES[ErrorCode.INTERNAL_ERROR])
            await response(scope, receive, send)


class RequestIdMiddleware:
    """Outside CORS, cover normal responses, errors, redirects and preflight."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        supplied = Headers(scope=scope).get("x-request-id")
        try:
            request_id = str(UUID(supplied)) if supplied else str(uuid4())
        except (TypeError, ValueError, AttributeError):
            request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_id_context.set(request_id)
        status = None

        async def with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, with_id)
        finally:
            # No query, URL, headers, body, token or personal information in logs.
            if status is not None and status >= 400:
                logger.info("request_error request_id=%s status=%s", request_id, status)
            request_id_context.reset(token)


def install_api_errors(app: FastAPI):
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    from sqlalchemy.exc import SQLAlchemyError
    app.add_exception_handler(SQLAlchemyError, handle_database_error)
    app.add_middleware(SafeUnhandledErrorsMiddleware)


def error_example(status: int, detail=None, *, code=None):
    code = code or STATUS_CODES.get(status, ErrorCode.INTERNAL_ERROR)
    value = MESSAGES[code] if detail is None else detail
    issues = value if isinstance(value, list) else []
    return ApiError(code=code, message=MESSAGES[code], detail=value, errors=issues,
                    request_id=UUID("12345678-1234-4234-8234-123456789abc")).model_dump(mode="json")


def documented_error(status: int, description: str, *, detail=None):
    model = ValidationErrorResponse if status == 422 else RateLimitResponse if status == 429 else ApiError
    return {
        "model": model,
        "description": description,
        "headers": {"X-Request-ID": {"schema": {"type": "string", "format": "uuid"}}},
        "content": {"application/json": {"example": error_example(status, detail)}},
    }

