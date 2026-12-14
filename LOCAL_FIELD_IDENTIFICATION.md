# Local template field identification

## Workflow

Case preparation defaults to deterministic local detection and does not call an external AI service. Users can explicitly choose AI Detection when organization authorization permits it; the AI result remains a suggestion and gets the same manual confirmation. System templates and custom versions with valid completed analysis keep the existing fast path. Valid declared placeholders can be reused. Otherwise preparation returns suggestions and unresolved blanks without modifying content or marking analysis complete.

The case wizard and supporting document creator display the shared field review panel. The custom template editor now uses that panel for reusable field review. Users can edit labels, keys, types, required status, and insertion paragraph; remove suggestions; add fields; or explicitly confirm that no fillable fields are needed. Case confirmation is bound to the selected template version and SHA-256 source digest. The workspace editor has separate preview and compile endpoints for the editable draft; its final save validates field schema against the active content and source digest before activation. The insertion compiler preserves surrounding source text, escapes text nodes, validates replacement spans before consuming underscore/dotted blanks, and does not accept replacement HTML.

## API

- `POST /api/clients/{client_id}/cases/template-prepare?method=local|ai` returns status and local findings. A review response contains `source_hash`, `language`, `findings`, `unresolved`, `catalog_field_keys`, `source_nodes`, `detection_method`, and a generic `ai_error` on optional AI failure.
- `POST /api/clients/{client_id}/cases/template-confirm` accepts `{ "case_data": <case request>, "confirmation": <field confirmation> }`.
- `POST /api/cases/{case_id}/supporting-documents/prepare` and `/confirm` provide the same workflow for supporting templates.
- `POST /api/templates/{template_id}/workspace/field-detection` takes `{ "version_id", "language_code", "source_html" }` and returns non-persistent local findings for an authorized editable custom draft.
- `POST /api/templates/{template_id}/workspace/field-confirmation` takes `{ "version_id", "source_html", "source_hash", "field_schema", "insertions", "confirm_no_fields" }`; it verifies the digest and compiles safe placeholders without writing. `PUT /api/templates/{template_id}/workspace` accepts the confirmed `field_schema` with content and completes the existing save/activation lifecycle. Omit `field_schema` to retain the existing pending-analysis behavior.

The case confirmation object contains `template_id`, `version_id`, `source_hash`, `field_schema`, `insertions` (`node`, Unicode code-point `offset`, field `key`, and optional paired `remove_start`/`remove_end` for a validated blank marker), and `confirm_no_fields`. An empty schema is rejected unless `confirm_no_fields` is explicitly true. A stale hash returns HTTP 409; invalid mappings or locations return HTTP 422. Existing completed analysis is immutable through this flow. Workspace confirmation compiles against the submitted editable source; the workspace save then validates the compiled placeholders, schema and active variant before activation.

## Catalog coverage

See [LOCAL_FIELD_DETECTION_COVERAGE.md](LOCAL_FIELD_DETECTION_COVERAGE.md). The current source catalog has 16 categories, 51 case types, and 298 system templates (51 primary, 247 supporting). The registry has 86 canonical keys, including 66 keys generated from system template schemas, and 24 shared multilingual base definitions. The generated case-type index tracks each schema key. English schema labels supplement the Hindi and Marathi aliases. The coverage report distinguishes catalog workflow coverage from per-pattern detection accuracy. Unknown and ambiguous content remains a manual configuration task.

The executed parameterized fixture validates every declared schema against shipped source markup and creates unfilled examples for all 298 system templates. In the latest run, 2,416/2,714 declared field-label uses mapped to their expected keys, 298 ambiguous generic `Date` labels remained unresolved, and none were mapped to a different key. This schema-label fixture result is not universal detection accuracy.

## Compatibility and operations

No migration or environment variable is required. Google Drive, encrypted database fallback, backup, and 15-day temporary content retention flows remain in the existing storage layer. Optional AI Detection is available in the review panel only when the existing organization preference permits external processing. A selected AI request uses a single model attempt; failures return local suggestions with a generic error so users can continue manually. Formatting behavior is unchanged.

## Performance measurement

On the local development environment, the detector processed a synthetic 484-character, 29-text-node template 500 times in 399.93 ms total (0.800 ms average per detection). Importing the detector and its dependencies took 490.64 ms in a separate fresh-process measurement. This is a local computation microbenchmark; HTTP, authorization, database, Google Drive, and browser latency were not included.

Follow-up realistic catalog fixture measurements were run on 2026-12-12 with warm imports. Values below are detector-only wall-clock measurements; every iteration parsed the source HTML and ran local matching.

| Fixture | Source size | Text nodes | Findings / unresolved | Iterations | Mean | p95 |
|---|---:|---:|---:|---:|---:|---:|
| Small shipped catalog template | 307 bytes | 10 | 7 / 1 | 300 | 0.305 ms | 0.526 ms |
| Medium shipped catalog template | 326 bytes | 11 | 8 / 1 | 200 | 0.392 ms | 0.623 ms |
| Large shipped catalog template | 613 bytes | 18 | 15 / 1 | 100 | 0.893 ms | 1.278 ms |
| Mixed Hindi/Marathi/English and Unicode punctuation | 1,055 bytes | 40 | 15 / 20 | 200 | 1.708 ms | 2.889 ms |

No API process was listening on port 8080 for this run and no dedicated database URLs were configured, so request duration, SQL query count, Drive downloads, hydration, confirmation/storage latency and actual HTTP AI request count could not be measured. The detector is deterministic and contains no provider/network call; the separate case-service test patches both AI entry points to fail if Local Detection invokes them.

Rollback by deploying the previous backend and frontend revisions together. The added confirmation API and review UI have no persistent schema dependency.
