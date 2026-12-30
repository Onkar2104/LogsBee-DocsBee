# DocsBee Backend

FastAPI backend for DocsBee.

## Local development

Keep the existing local service ports configured in your `env/.env`; this feature does not change the API port or URL prefix.

## Transcription providers

DocsBee keeps `faster-whisper` as its default transcription provider. An optional AI4Bharat IndicConformer provider is available for Hindi (`hi`) and Marathi (`mr`). Both providers use the existing authenticated `POST /api/transcriptions/` endpoint and return the same transcript response shape. The selected provider is included as `transcription_provider` in the response.

### Existing Whisper provider

```env
TRANSCRIPTION_PROVIDER=whisper
WHISPER_MODEL_SIZE=small
WHISPER_DEVICE=cpu
WHISPER_COMPUTE_TYPE=int8
```

Whisper supports automatic language detection. You can continue using `language=hi` or `language=mr` to force a language.

### Optional AI4Bharat IndicConformer provider

IndicConformer requires AI4Bharat's NeMo fork. It is intentionally not added to the normal `requirements.txt`, because NeMo/PyTorch has a substantial dependency footprint and may conflict with an existing Whisper environment. Install it in a dedicated Python environment first, following AI4Bharat's official instructions:

```bash
git clone https://github.com/AI4Bharat/NeMo.git
cd NeMo
git checkout nemo-v2
bash reinstall.sh
```

Official setup and model references:
- [AI4Bharat IndicConformer repository](https://github.com/AI4Bharat/IndicConformerASR)
- [Hindi model card](https://huggingface.co/ai4bharat/indicconformer_stt_hi_hybrid_ctc_rnnt_large)
- [Marathi model card](https://huggingface.co/ai4bharat/indicconformer_stt_mr_hybrid_ctc_rnnt_large)

**Hugging Face access is required:** these model repositories require you to sign in and accept the access conditions for each language model before downloading. Open the [Hindi model page](https://huggingface.co/ai4bharat/indicconformer_stt_hi_hybrid_ctc_rnnt_large) and [Marathi model page](https://huggingface.co/ai4bharat/indicconformer_stt_mr_hybrid_ctc_rnnt_large), sign in, and accept the repository conditions. Then authenticate the same runtime with a Hugging Face read token (for example, run `hf auth login` in that environment). Never commit the token or put it in frontend configuration.

**Windows note:** AI4Bharat's NeMo installation is Linux-oriented. For this Windows development setup, use WSL2 with Ubuntu (or a Linux machine) rather than assuming the `reinstall.sh` instructions will work in native PowerShell. Install NeMo and run Uvicorn inside the same Linux environment.

After installing AI4Bharat NeMo into the Python environment used by DocsBee, set:

```env
TRANSCRIPTION_PROVIDER=indicconformer
INDICCONFORMER_DEVICE=cpu
```

Restart the DocsBee backend. Send `language=hi` for Hindi or `language=mr` for Marathi. IndicConformer does not use Whisper-style automatic language detection in this integration, so an explicit language is required. You can also test without changing `env/.env` by passing `provider=indicconformer` on the transcription request. The first request downloads the selected model from Hugging Face and loads it into memory; later requests reuse the in-memory model.

IndicConformer expects 16 kHz mono WAV input. The backend converts supported uploaded audio to that format using PyAV before inference. The model response does not provide word-level timestamps or confidence, so the API returns a single full-audio segment and `language_probability: null` for this provider.

### Hardware note

CPU inference is supported but may be slow. `INDICCONFORMER_DEVICE=cpu` is the safe default for systems without a compatible NVIDIA GPU. Do not set it to `cuda` unless PyTorch, CUDA, and the GPU driver are installed and compatible. Model weights are downloaded on first use and require internet access.

### Endpoint

`POST /api/transcriptions/` (requires a Logsbee Bearer access token)

Multipart form data: `file` (required). Query parameters: `language` (optional for Whisper; required as `hi` or `mr` for IndicConformer) and `provider` (`whisper` or `indicconformer`, optional; defaults to `TRANSCRIPTION_PROVIDER`). Audio uploads are limited to 25 MB. Google Drive backup remains best-effort and is unchanged.


## AI document formatting

Formatting is manual: the user chooses **Format Document**. The original transcript remains in the `documents.content` column; formatted content is stored separately in `document_format_versions`. The API exposes version listing, loading, replacing, creating a new version, selecting the active version, and retrying its Google Drive backup.

The backend uses the fixed Gemini `gemini-3.8-flash` model through Google's REST API with structured JSON output. The model is intentionally fixed rather than configurable so this feature cannot silently switch to a different model. Google currently lists Gemini 3.8 Flash as free of charge on the Free tier, with usage limits; upgrading the API project to a paid tier changes the applicable billing terms. Free-tier content may be used by Google to improve its products, so avoid sending sensitive or confidential transcripts until an appropriate consent and privacy experience is added. See [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing) and [structured outputs](https://ai.google.dev/gemini-api/docs/structured-output).

Set these server-only environment variables on the backend (never in Vite/frontend variables):

```env
GEMINI_API_KEY=your_google_ai_studio_api_key
DOCUMENT_AI_TIMEOUT_SECONDS=180
```

The feature does not run formatting automatically when a document is saved. A formatting request creates a new version. Users can edit and replace the selected version or save the edited content as a new version. Original and formatted DOCX files use separate Google Drive files. DocsBee retains database copies when Drive backup succeeds or fails.


## Environment configuration

Use the `env/` directory. Copy `env/.env.example` to `env/.env` and `env/.env.cron.example` to `env/.env.cron`; populate private values locally. For isolated production configuration use `env/.env.production.example` as a reference and select `env/.env.production` explicitly. Never commit real environment files. Legacy root-level .env and .env.cron files remain supported when the corresponding env/ file is absent. See DEPLOYMENT.md and CRON_DEPLOYMENT.md.

## Payment email delivery

`EMAIL_DELIVERY_MODE=internal` uses the existing SMTP or Mailjet configuration. With `external`, the manual and scheduled email reminders and PDF receipts use the centralized queue. Existing payment flags, consent, preferences and delivery claims still apply. An `accepted` attempt means the selected transport accepted the email for delivery. Receipts have a 256 KiB PDF limit in external mode, and queued reminders expire at the end of their eligible send day in India time.

1. Start the centralized API on port 8090 and its worker using the email service README. Choose mock delivery or local Mailpit for isolated tests.
2. Register a dedicated `docsbee-backend` identity with issuer `docsbee-backend`, product `docsbee`, default audience `logsbee-email-service` and only `email:send`. Use a separate key ID and private PEM from the identity backend. Mount the PEM outside the checkout with access restricted to the process.
3. Configure the variables in `env/.env.example`, using the production profile's HTTPS URL in production. Explicitly opt into loopback HTTP only during local tests. Run identity on port 8000 and start DocsBee from its own virtual environment with `python -m uvicorn main:app --host 127.0.0.1 --port 8080`.
4. Send a receipt or consented reminder from disposable records and verify the queued message in the local worker or sink. Use `python -m pytest -q tests/test_external_email_client.py tests/test_reminder_schedule.py` for provider-free tests.

The HTTP-triggered reminder job uses the API process settings. A standalone reminder job can inherit the application environment or receive explicit overrides in its CRON profile. Use the existing status ledger to review uncertain submissions and use the existing explicit resend flow for receipts. For manual rollback, restore `EMAIL_DELIVERY_MODE=internal` with the existing provider credentials and restart each email-sending process. Review pending centralized work during the switch.

## API contracts for frontend developers

Open Swagger at http://127.0.0.1:8080/docs or download the machine-readable OpenAPI document at http://127.0.0.1:8080/openapi.json. The configured API prefix remains unchanged.

- The Responses section documents the existing successful JSON shapes, including nested objects, list items, nullable fields and the pagination shape specific to each endpoint.
- Payment amounts are decimal **strings** in INR; display them as formatted currency without doing floating-point accounting. Payment summary fields can be absent depending on permissions and scope.
- Handle HTTP status codes separately from response bodies. Most application errors have a string `detail`; a 422 may instead have a list of field validation issues. Readiness errors have a structured `detail`. Unhandled server or proxy/network errors may not be JSON; use a safe fallback message in the UI.
- File download endpoints return binary data with a Content-Disposition header, not JSON. The Google Drive OAuth callback returns a browser redirect (307), not a JSON success envelope.
- A 204 has no body. Permanent template deletion can also return 202 with `{"status":"queued"}` when Drive cleanup is queued.
- The documented error examples are illustrative; actual detail text depends on the endpoint and circumstances. Do not match errors by message text or assume every listed status can occur in every request.
- Internal scheduled-job routes remain excluded from Swagger. No supported public endpoint was removed.

The existing public response models remain enabled. New models under `app/schemas/response_contracts.py` are attached using `responses=` metadata instead of enabling response-model filtering on previously untyped dictionary routes. The root and two health endpoints now have exact models matching their existing success payloads. No database migration or new environment variable is required.

Run the contract tests without calling the endpoints:

```powershell
python -m pytest -q tests/test_openapi_response_contracts.py
```

For runtime compatibility, run the entire existing test suite in the normal development environment as well.

## Standardized API errors

Successful response bodies, no-content responses, file downloads and redirects keep their existing formats. HTTP errors have a common envelope: `success: false`, `code`, `message`, `data: null`, legacy `detail`, `errors` (safe field issues), and a UUID `request_id`. The HTTP status remains authoritative. The legacy `detail` remains a string, validation array or supported structured object; internal 5xx and unsafe diagnostics are deliberately replaced with generic messages. Validation entries no longer echo submitted values or context, and custom validator text is normalized to safe messages. SlowAPI rate-limit errors retain the legacy `error` field where applicable.

All application HTTP responses include `X-Request-ID` (a validated UUID from the caller or a generated UUID); CORS exposes it. Use the error code for program logic and the safe message for UI feedback. Error logs include the request ID and status or exception class, without raw body, query, authorization or provider details. Proxies and disconnected networks may return non-JSON errors or no request ID. A timed-out write does not prove that the operation failed; verify its outcome before retrying.

Feature-specific codes are set explicitly at selected business-error call sites; other failures use status-based codes. No database migration or configuration changes are required. Run:
```powershell
python -m pytest -q tests/test_standardized_api_errors.py tests/test_openapi_response_contracts.py
```
and the complete regression suite before deployment.

## Request validation

See the [API validation matrix](docs/validation-coverage.md) for operations, request models, declared constraints and verification gaps. Inspect the generated OpenAPI specification for the current contract. The 422 examples include indexed allocations and multiple simultaneous issues.

Use FastAPI parameter types for identifiers, filters and pagination. Declare write contracts in app/schemas or beside the route model. Keep patch omission, explicit null and optional blank values distinct according to the existing model. Place field constraints on the field, use field_issue for conditional Pydantic failures and use FieldValidationError for service rules after access checks. Preserve account filters, duplicate checks, transactions, idempotency and existing status codes. A nested service can prepend the parent field before rethrowing. For dynamic template values pass the validated schema error map to TemplateValidationError.

The handlers in app/core/api_errors.py preserve success, code, message, data, detail, errors and request_id. A rejected request may contain several errors. Each has a loc array such as `["body", "allocations", 0, "amount"]`, a stable type and a fixed msg. Consumers should prefer errors and fall back to detail. Some legacy business and provider failures provide a general detail only. The response header includes X-Request-ID. Add new public validation messages to the fixed table. Exclude submitted input, exception context and provider response text. Keep permission and resource access checks ahead of service validation.

Exercise each new field with a valid value, missing or null input, the accepted limits and an invalid direct HTTP request. Check field locations and redaction in tests/test_field_validation.py. Run the full pytest suite with an unused temporary directory. The PostgreSQL tests require dedicated local test databases. Set VOICEDOCS_TEST_DATABASE_URL for the fixture-managed schema and VOICEDOCS_TEMPLATE_TEST_DATABASE_URL for a separate migrated database. Use the postgresql+psycopg driver with a local host and a database name ending in _test.
