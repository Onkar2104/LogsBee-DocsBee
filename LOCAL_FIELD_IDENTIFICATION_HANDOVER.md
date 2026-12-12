# DocsBee Local Field Identification — Development Handover

**Prepared:** 2026-12-12
**Purpose:** transfer the current state to a new Codex session. This is a status and continuation guide, not a claim that every original requirement is complete.

## Repository and branch state

| Repository | Path | Branch | Baseline HEAD immediately before the 2026-12-12 continuation |
|---|---|---|---|
| Backend (`logsbee-VoiceDocs-Backend`) | `D:\Work\Logsbee\logsbee-VoiceDocs-Backend` | `feature/local-template-field-identification` | `bfa69de` — Add local field identification development handover (implementation before continuation work) |
| Frontend (`logsbee-VoiceDocs-Frontend`, app under `voicedocs`) | `D:\Work\Logsbee\logsbee-VoiceDocs-Frontend` | `feature/local-template-field-identification` | `6b00c84` — Add local template field review to case flows |

Latest implementation commits before this handover update: backend `6d78f631bcb1366eb8f50a96fe61c351174a2edd` (`Complete local template field review integration`) and frontend `c8147da3f74982f4f649e3332278999477d1f6bb` (`Add reusable field review to template editor`). The backend branch will have a later documentation-only commit for this handover file.

Backend feature work also includes `5fcdebb` (review workflow), `a088f58` (reuse validated declared fields), and `7fecbef` (authenticated user passed to consent check). The frontend feature branch was based on compatible performance work at `975bf75852055d2b4ec937f6878ec19701e44d6d`. Do not merge these branches into `main` or modify the performance branch.

The project is DocsBee (formerly VoiceDocs), a legal document/case management product for Indian legal professionals. Backend stack: FastAPI, SQLAlchemy, PostgreSQL, Alembic. Frontend: React, Vite, Tiptap. A separate `logsbee-user` service provides identity/organization functions. Local ports in the original project brief: identity 8000, backend 8080, frontend 5173.

## Source requirements and status

The approved request is in the original project brief supplied by the user (see `Pasted text.txt` in the Codex attachment, if available). Its core objective: any catalog case/template should support case creation without requiring external AI; deterministic local detection is the default, manual review/configuration is always available, and AI is an explicit optional enhancement protected by existing organization consent. Preserve wording, permissions, versions, storage, and security. Cover every catalog category, case type, primary and supporting template, including custom templates, without claiming perfect automatic recognition. Formatting policy has since been superseded by AI-only automatic formatting; do not change local field identification or add infrastructure.

Read these backend documents first:

- [`LOCAL_FIELD_IDENTIFICATION.md`](LOCAL_FIELD_IDENTIFICATION.md) — current workflow and API behavior.
- [`LOCAL_FIELD_DETECTION_COVERAGE.md`](LOCAL_FIELD_DETECTION_COVERAGE.md) — generated catalog and recognition coverage (consult the full table, not just its summary).
- [`PERFORMANCE_OPTIMIZATION.md`](PERFORMANCE_OPTIMIZATION.md) — performance contracts and preserved optimizations.

Phase status against the approved sequence:

| Phase | Status at handover |
|---|---|
| A — audit catalog and prior implementation | Completed sufficiently to generate the catalog report. Re-check catalog if it has changed. |
| B — canonical registry | Implemented: generated schema-backed registry and shared definitions. |
| C — category/case-type vocabulary and catalog workflow | Broad catalog coverage implemented; detection remains rule/alias based, not exhaustive semantic coverage. |
| D — safe metadata and unresolved blanks | Implemented for supported deterministic patterns and manual review. |
| E — preview/review/confirmation APIs | Implemented for case creation workflow. |
| F — primary and supporting template case flows | Implemented in backend and case wizard. |
| G — manual field configuration UI | Implemented in shared review panel: add/edit/remove, mapping/type/required/insertion review and explicit no-fields confirmation. |
| H — optional AI and recovery | Existing consent enforced; explicit AI path is optional and has a single attempt/fallback. Exercise failure modes further. |
| I — reusable template editor integration | Implemented during the 2026-12-12 continuation: custom draft editor uses shared review UI and dedicated local detect/compile endpoints; confirmed schema is persisted on the existing workspace save/activate path. Browser workflow has not been manually exercised. |
| J — performance | Request-local optimizations preserved. Catalog-based detector benchmarks recorded in `LOCAL_FIELD_IDENTIFICATION.md`; no live HTTP/Drive/database endpoint benchmark because backend was not running and test DB credentials were unavailable. |
| K — security/regression | Local editor endpoints recheck managed-template/editable-draft permission; confirmation compiles server-side and save validates placeholders/schema/digest. Full backend and frontend automated suites pass as reported in the continuation summary. PostgreSQL tests and browser/e2e/Drive flows remain unverified. |
| L — report | Coverage and workflow docs updated; this handover should be amended with the final commit/test results before completion. |

## Implemented architecture

### Local detection engine and registry

Backend entry point: `app/services/local_template_field_analysis.py`. It parses sanitized template HTML/text into supported text nodes, matches explicit placeholders and recognizable blank patterns, and returns deterministic findings plus unresolved blanks for human review. Matching uses normalization/aliases while insertion must preserve the original source bytes/text and Unicode. The engine does not infer legal facts. Ambiguous/unknown regions remain reviewable rather than being silently filled. Existing declared schemas/placeholders and valid completed analyses are reused to avoid unnecessary analysis.

The generated canonical registry is `app/resources/legal_templates/v1/canonical_fields.json`. It combines shared multilingual definitions with field definitions derived from shipped template schemas; the case-template analysis layer adds schema labels/keys to make catalog-specific fields available. Internal keys remain stable (`client.*`, `case.*`, `details.*`); client mapping must be explicit, never inferred merely from party labels. Keep the generated data aligned with catalog/seed schemas and inspect its generator/source before editing generated entries manually.

Supported rule families include declared `{{namespace.field_key}}` placeholders, explicit empty labels, labeled underscore/dotted/ellipsis blanks, and repeated inline labeled blanks. Source locations identify text nodes and offsets used by the review/confirmation flow. Insertion is compiled server-side after validation; do not accept replacement HTML from the browser. Safe HTML validation and existing storage lifecycle remain authoritative.

Catalog figures from the current generated report: **16 categories, 51 case types, 298 system templates (51 primary, 247 supporting), and 86 canonical keys**. The registry count includes 66 keys found in system schemas and 24 shared base definitions (some overlap/aggregation may apply; use the report/generator as source of truth). English/Hindi/Marathi aliases are present, supplemented largely by English schema labels. These numbers describe catalog/workflow coverage, not detection accuracy. Coverage tests include case-type smoke coverage and shared fixtures; they do not provide an individual positive fixture for every template.

### Case preparation lifecycle

1. Route authenticates user and checks organization/client/template visibility and permission.
2. Resolve selected template/version through existing services/storage. Reuse valid system schemas, declared placeholders, and completed analysis where applicable.
3. Local method (default) runs deterministic detection; explicit AI method is gated by organization AI processing permission and uses existing analysis infrastructure. AI failure returns local/manual continuation with a generic error.
4. Prepare returns a review-required response with field suggestions and unresolved blanks. No incomplete suggestion set is persisted as completed analysis.
5. Frontend user edits field schema and insertion mappings or explicitly confirms no fillable fields.
6. Confirm re-resolves/revalidates permissions, source digest, template/version, schema and insertion locations, then persists through existing version/storage lifecycle. A stale source is rejected. Case creation proceeds using the confirmed version/configuration.

Primary case templates and supporting documents use the shared concepts/components. Completed definitions and pinned versions used by existing cases must remain immutable; create a new version under existing rules when changes are required.

## Backend API contracts

See `app/api/routes/cases.py`, `app/schemas/legal_template_fields.py`, and `app/services/case_template_analysis.py` for authoritative implementation details.

- `POST /api/clients/{client_id}/cases/template-prepare?method=local|ai` — request body is the existing `CaseCreationRequest`; omitted method defaults to local. Response includes preparation status/template/version identifiers and whether review is required. Review payload includes `source_hash`, `language`, `findings`, `unresolved`, `catalog_field_keys`, `source_nodes`, and `detection_method`; an AI fallback may include generic `ai_error`. Source nodes are bounded (up to 300 nodes, text clipped to 500 characters), so large templates need careful continuation work.
- `POST /api/clients/{client_id}/cases/template-confirm` — `{ "case_data": <CaseCreationRequest>, "confirmation": { "template_id": ..., "version_id": ..., "source_hash": ..., "field_schema": ..., "insertions": [...], "confirm_no_fields": boolean } }`. Each insertion identifies a source node, Unicode code-point offset and canonical field key. Empty schema requires explicit `confirm_no_fields: true`.
- `POST /api/cases/{case_id}/supporting-documents/prepare?method=...` and corresponding `/confirm` — analogous review flow for supporting templates.

Expected errors documented in the feature notes: stale digest -> HTTP 409; invalid schema/mapping/location -> HTTP 422; authorization follows existing route conventions. Confirmation payload values are untrusted and must always be verified server-side. Review the exact live Pydantic response models before changing clients; do not widen the contract by assumption.

## Frontend review workflow

Frontend branch feature commit `6b00c84`; inspect `voicedocs` API clients, case creation wizard, supporting-document flow, and shared field review components to locate exact files. The existing four wizard stages (client, case information, template, payment) remain; review is integrated within template selection rather than adding a stage. Local Detection is default. AI Detection is explicitly selected and only available when the backend preference permits it; no provider name is shown and no consent checkbox was reintroduced. The shared review UI exposes findings/unresolved blanks and allows edits/additions/removal, field configuration, insertion selection, and explicit no-fillable-fields confirmation. Preserve wizard state on errors and maintain theme/responsive conventions. The feature has not been integrated into reusable template authoring/editor workflows.

## Changed files and ownership

Backend implementation commits changed/added:

- `app/api/routes/cases.py`
- `app/schemas/case.py`, new `app/schemas/legal_template_fields.py`
- `app/services/case_template_analysis.py`
- `app/services/legal_template_analysis.py`, `app/services/legal_template_analysis_validation.py`
- new `app/services/local_template_field_analysis.py`
- new `app/resources/legal_templates/v1/canonical_fields.json`
- `tests/test_legal_template_analysis.py`, new `tests/test_local_template_field_analysis.py`
- `LOCAL_FIELD_IDENTIFICATION.md`, `LOCAL_FIELD_DETECTION_COVERAGE.md`

Frontend feature commit changes are in `voicedocs`; identify the exact changed file list with `git show --stat 6b00c84` / `git show --name-status 6b00c84` before editing. The backend also contains prior performance optimization work; do not attribute those unrelated commits/files to this feature. This handover commit should contain documentation only.

## Security, storage and important decisions

- Local detection does not send template content externally. AI is explicit, organization-consent gated, and failure must not block manual completion. Do not add provider credentials/content to logs or UI.
- Preserve organization isolation, template ownership/visibility, client/case authorization, sensitive-field authorization (including Aadhaar rules), source-hash verification, insertion validation, concurrency/version rules, and sanitized HTML handling.
- Never assume petitioner/applicant/respondent/etc. is the selected client. Ambiguous party roles belong in case-specific details unless the user confirms a mapping.
- Keep system templates in their repository. Custom template/document content uses authorized Google Drive storage; encrypted DB fallback is limited to existing conditions. Preserve automatic backup and 15-day temporary content retention. Do not create permanent confidential-content DB copies or change retention.
- No migration or new environment variable is required specifically for local field identification. The existing AI preference system/migration remains part of the base branch and must not be bypassed.
- Confirmation is bound to template/version/source digest and revalidates server-side. Do not trust browser hashes, offsets or schemas. Check idempotency carefully if changing confirmation behavior.
- Unknown/ambiguous patterns require review; no statistical confidence is invented. Matching normalization must never rewrite legal source text.

## Performance work that must be preserved

See `PERFORMANCE_OPTIMIZATION.md`. Keep the metadata-only paginated template-version list (content fetched only for selected version), request-local verified-content/Drive-row/token reuse, request isolation and cache key dimensions (org/owner/resource/version/storage references/checksums), 8-entry/2 MiB cache bounds, checksum verification, pooled Drive HTTP lifecycle, and opt-in aggregate `Server-Timing` instrumentation. Do not introduce cross-request or cross-user content caches. Avoid duplicate frontend requests and repeated hydration/parsing. Preserve revision save behavior and the existing AI consent controls. No live Drive/Gemini benchmark was run as part of this work.

The field detector microbenchmark in the feature note used a synthetic 484-character/29-text-node template over 500 iterations: 399.93 ms total, 0.800 ms per detection. Fresh-process import measurement: 490.64 ms. This excludes HTTP, auth, DB, Drive and browser latency; it is not a case-prepare endpoint benchmark.

## Tests and PostgreSQL integration

Continuation verification (2026-12-12): **987 backend tests passed, 16 skipped, 3 subtests passed** (18.96 s); **35 frontend tests passed**; ESLint passed; Vite build passed with the existing large-chunk warning. Focused field/workspace tests: **367 passed**. The 16 backend skips are opt-in DB tests because test URLs are unset. No browser, full case-creation DB e2e, live Drive, live AI or PostgreSQL integration run is claimed.

Backend integration files: `tests/test_legal_template_foundation.py` uses `VOICEDOCS_TEMPLATE_TEST_DATABASE_URL`; `tests/test_postgres_storage_concurrency.py` uses `VOICEDOCS_TEST_DATABASE_URL`. Both URLs require separate dedicated local databases ending in `_test`, driver `postgresql+psycopg`, localhost/loopback, and no URL query options. The foundation test requires current Alembic head. The storage test creates and drops a UUID-named isolated schema; its role needs schema creation permission and `pg_trgm` installation/visibility.

**Current environment blocker:** PostgreSQL 17 is running and accepts connections on localhost:5432, but both test URL variables are unset. Non-interactive `psql` failed with `fe_sendauth: no password was supplied`; no database names or data were inspected. Ports 8080 and 5173 are not listening. Ask a local PostgreSQL administrator to create dedicated test resources in pgAdmin or an authenticated `psql` prompt; never reuse a development or production database:

```sql
CREATE ROLE docsbee_test_user LOGIN;
CREATE DATABASE docsbee_template_test OWNER docsbee_test_user;
CREATE DATABASE docsbee_storage_test OWNER docsbee_test_user;
```

Set a local test password for the role in the administration UI. From backend repo PowerShell, substitute its URL-encoded credentials:

```powershell
$env:DEBUG = "false"
$templateTestUrl = "postgresql+psycopg://docsbee_test_user:PASSWORD@localhost:5432/docsbee_template_test"
$storageTestUrl = "postgresql+psycopg://docsbee_test_user:PASSWORD@localhost:5432/docsbee_storage_test"
$env:DATABASE_URL = $templateTestUrl
$env:VOICEDOCS_TEMPLATE_TEST_DATABASE_URL = $templateTestUrl
$env:VOICEDOCS_TEST_DATABASE_URL = $storageTestUrl
$pytestBase = Join-Path "D:\Work\Logsbee\pytest-tmp" ("pg-template-tests-" + [guid]::NewGuid().ToString("N"))
& .\.venv\Scripts\python.exe -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw "Alembic migration failed; integration tests not started." }
& .\.venv\Scripts\python.exe -m pytest --basetemp $pytestBase -p no:cacheprovider -q `
  tests/test_legal_template_foundation.py `
  tests/test_postgres_storage_concurrency.py
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL integration tests failed." }
Remove-Item Env:DATABASE_URL, Env:VOICEDOCS_TEMPLATE_TEST_DATABASE_URL, Env:VOICEDOCS_TEST_DATABASE_URL, Env:DEBUG
```

Alembic migrates only `docsbee_template_test`; the storage suite connects only to `docsbee_storage_test` and manages a temporary isolated schema. The explicit basetemp avoids pytest scanning the restricted user temp directory. If setup fails, report the exact prerequisite; do not silently call DB tests passed.

## Known limitations / issues to investigate

1. Template editor integration is implemented at API/UI level, but a manual browser workflow and full save/activation verification remain outstanding.
2. Recognition is conservative and pattern-driven. Schema-label coverage is measured, not general document accuracy. English schema labels dominate; native-language examples need systematic review across all 51 case types.
3. `catalog_field_keys` are returned for review context but are not yet used to constrain/rank every finding. Improve relevance without hiding valid manual options.
4. Per-template source-derived fixtures cover schema labels and all declared keys; there is not a distinct real native-language sample for every category/case type.
5. Review payload truncation (300 nodes, 500 chars per node), manual first-nonempty-node insertion defaults, long/complex templates, and repeated insertion points need browser and boundary tests.
6. Matching/idempotency unit tests cover stale digests and schema-different replay. PostgreSQL concurrency, rollback, organization isolation and full confirmation persistence remain unverified here.
7. PostgreSQL-backed template foundation/storage tests and complete case-creation/supporting-template/document-generation e2e were not run because dedicated DB credentials are unavailable and local API services were not started.
8. Vite build warns about `html2pdf.js` at 935 kB. It is already dynamically imported for PDF export and lazy, so further splitting is not warranted as part of this feature; the 429 kB shared formatting-related chunk is below the warning threshold. No unrelated bundle change was made.
9. Complex/unsupported HTML must remain intact and manual; do not broaden parsing by weakening sanitizer.

## Recommended continuation sequence

1. Verify branch and commit state; read route/schema/service/UI code and the three linked feature documents.
2. Configure the two dedicated local test databases above and run Alembic plus both PostgreSQL integration suites.
3. Manually exercise custom template editor detect/review/confirm/save/activation and verify active and historical versions; then exercise primary and supporting case flows through document generation.
4. Expand native Hindi/Marathi/mixed-language real-content examples and contextual ranking. Keep ambiguous roles unresolved and preserve manual access.
5. Add DB-backed confirmation/concurrency/rollback/org-isolation tests and finish manual responsive/theme/error-state verification.
6. Measure warmed HTTP prepare/confirm through opt-in `Server-Timing`, including SQL, Drive, hydration and AI-call counts. Preserve cache scope/bounds.
7. Re-run full backend, PostgreSQL, frontend tests/lint/build and document skips. Keep changes on the two feature branches; do not merge to `main`.

## Acceptance criteria for feature completion

- Any catalog category/case type and primary/supporting template can proceed through case creation without external AI availability; custom templates and already-declared placeholders/valid completed analysis keep safe reuse paths.
- Local Detection is default; AI is explicit, consent-gated, generic in UI, bounded, and failure never discards local/manual state or blocks valid manual completion.
- Review supports edits/additions/removal, type/required/mapping choices, repeated and unresolved blanks, insertion placement, preview/confirmation and explicit no-fields acknowledgement.
- Server revalidates permission, template/version, source digest, schema and locations; stale/invalid input is rejected; retries are safe/idempotent; completed/pinned versions remain immutable.
- Original wording, populated facts, Unicode, supported HTML structure and existing placeholders remain intact. No placeholder is inserted inside a label, word or Unicode sequence. Unknown/ambiguous content is never silently filled.
- Client mappings are explicit; sensitive-field restrictions, org isolation, sanitized HTML, Drive/encrypted-fallback/backup/15-day retention policies remain unchanged. No confidential content/credentials enter logs.
- Catalog report/test validation covers every current and newly added catalog entry; it distinguishes workflow coverage from detection accuracy and records multilingual aliases, rules, tests and manual gaps.
- Template editor integration is completed or explicitly agreed out of scope by product owner; the current AI-only automatic formatting policy remains intact.
- Backend full suite, dedicated PostgreSQL integration suite, frontend tests/lint/build and key end-to-end/manual flows are executed and reported truthfully. Measured timings meet targets where applicable or include a documented explanation. Both feature worktrees finish clean; neither feature branch is merged into `main`.
