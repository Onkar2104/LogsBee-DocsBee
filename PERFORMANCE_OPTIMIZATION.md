# Performance optimization notes

This branch contains the first performance changes for template version history, shared Drive operations and document opening. No database migration or production infrastructure change is required.

## Timing instrumentation

Set `PERFORMANCE_TIMING_ENABLED=true` on the backend to emit one aggregate `Server-Timing` header. The header records application time, SQL execution and query count, authorization and identity calls, Drive connection/token/folder/search/HTTP work, content upload/download, checksum/encoding/decoding/resolution/hydration/staging/backup, DOCX parsing/generation, Gemini processing/retry delay, and document serialization. `PERFORMANCE_TIMING_ENABLED=false` (the default in the example files) disables response timing.

Values contain elapsed milliseconds and operation counts only. The instrumentation does not log content, credentials, tokens or user identifiers. Nested measurements overlap: for example, `drive_download` is included in `content_resolve`, and `drive_token_refresh` is included in `drive_token`; do not add nested durations together.

## Template version-list API

`GET /api/templates/{template_id}/versions` now returns version metadata and the existing 10-record pagination. It no longer returns content fields. Language, schema, review/activation metadata, storage/retention status, reviewer ID, timestamps and latest usable version data remain available. Clients load selected content through `GET /api/templates/{template_id}/versions/{version_id}`. This is an intentional response-contract change for the list endpoint; update external clients that previously relied on content embedded in list items.

## Request-local reuse

The backend shares verified template content, Google Drive connection rows and freshly issued access tokens within a single request. The cache is isolated by request and keyed with organization/owner/resource/version/storage references and checksums where applicable. It is bounded to eight entries and 2 MiB. It is discarded when the request ends, including when response timing is disabled. Authorization remains in the existing route/service path, and Drive content is checksum-verified before caching. Writes change the cache identity through storage metadata; no browser or persistent content cache is added. Drive HTTP uses a shared connection pool with per-call authorization headers; the pool closes at application shutdown.

## Workspace revision save follow-up

Creating a draft revision copies the selected activated version's content without changing that source version. When the source already has canonical Google Drive metadata owned by the same template owner, the new draft inherits that file ID and SHA-256 metadata. The existing post-commit backup stage recomputes the new draft's canonical snapshot digest; it reuses the reference only when the exact payload still matches. A mismatch continues through the existing Drive upload path, so content changes are not attached to a stale object. No Drive file is deleted and no storage policy or retention limit changes. Revisions whose source lacks a matching owner-scoped canonical reference continue through the established backup workflow.

The revision endpoint response already includes the newly created draft content. The template editor now seeds its selected-version state from that mutation response and skips the follow-up detail fetch for that same version. The refreshed metadata list still loads and selects the draft normally. This removes the avoidable post-revision content request; it does not remove the initial authorized source-content resolution needed to create the copy.

Verified Drive content bytes are now cached only within the request after checksum validation. The cache key includes the database session, owner, Drive file ID and expected digest. This lets template resolution, verified cleanup and response hydration share the same verified object while keeping owner/request isolation. Cached bytes count toward the existing 2 MiB bound; larger objects are fetched and verified normally but are not cached. Tests verify a single physical GET for repeat reads and a separate GET for a different owner. Live revision counts remain unverified.

These are code-level operation reductions; no live Google Drive benchmark was run in this workspace. Verify with the same owner and template using `Server-Timing`: for a source with canonical metadata matching the copied payload, the revision save should have no staging upload or file search, and the frontend should not issue a second detail GET for the newly created revision. If copied content does not match the source digest, an upload remains required.

## Legal template formatting reliability

The reusable-template formatter called the shared document formatter with `template_improvement=true` but no legal context. The shared formatter only selected its compact layout-only schema when both the flag and legal context were present. Without context, it sent the generic document-generation schema and asked Gemini to return a complete structured document. The template route then compared the generated text with the source and returned HTTP 502 if any wording differed. This explains the observed wording-preservation failure; the exact model output for the reported 169.62-second request was not captured, so it is not possible to say which specific word or structure caused that individual rejection.

Template improvement now selects the compact layout-only schema based on the mode flag alone. Gemini receives indexed source lines and returns only a role for each line. The renderer takes all visible text from the original source and preserves its existing inline markup. Existing lists, tables, and structures that cannot be safely mapped retain their sanitized original layout. An invalid or unavailable AI layout falls back deterministically to the original wording; the response includes `formatting_method: "local"`, and the editor tells the user that AI formatting did not complete. Successful classification returns `formatting_method: "ai"`. This API addition is backward compatible for clients that ignore unknown response fields.

## Formatting methods and external AI consent

Automatic document and reusable-template formatting is AI-only. Omitted formatting methods default to AI; template requests specifying other methods are rejected. Failed AI formatting must not return a successful local substitute.

External AI processing is governed by the organization preference at `GET/PUT /api/preferences/ai-processing`. A new organization has no preference row, which means processing is disabled. Only an organization administrator can change the setting; enabling it records the administrator and update time. AI formatting, template translation, and AI template-field analysis check the setting on the server before calling the provider. Local template saving and deterministic field identification do not require external AI consent. Automatic formatting requires organization consent. Migration `0041_account_ai_preferences` introduces the preference table.

The editor offers one automatic formatting action. Failed AI formatting retains the original content and reports an error.

## V4 limits and follow-up

The repository has a `formatting_jobs` metadata table, but no worker, job polling API, or restart recovery path uses it. Long AI formatting remains a synchronous request, and the UI progress display reflects request stages rather than provider-reported progress. Turning the metadata table into a durable queue requires a worker lifecycle, source re-resolution and authorization, AI-consent rechecks, idempotency, stale-source validation, retry controls, and a reviewed temporary-output policy. No Redis, paid worker, or PostgreSQL storage of AI input/output was introduced. A future queue can use an existing worker host if one is available, or can be designed around database polling after deployment capacity and encrypted temporary-output handling are approved. No live Gemini or Google Drive benchmark was run for this increment.

Google OAuth token reuse remains request-local. Cross-request token caching was not added because the deployment can run multiple backend instances and the existing encrypted credential row is the authoritative refresh-token state. A safe shared cache would need coordinated refresh and rotation handling plus disconnect/reconnect invalidation; no shared cache service was introduced. Canonical content remains checksum-verified and request-local reuse remains scoped to an authorized request. This increment did not perform live Google Drive lifecycle or concurrency operations, and it did not delete Drive objects or production data.

Server logs for a template layout request include the selected model, provider duration, finish reason, input/output character counts, block count, token counts when provided by Gemini, attempt count, and validation result. They do not include source text, prompts, credentials, or provider response content. The model remains the existing `gemini-3.8-flash`; no paid-model change, timeout increase, environment variable, migration, worker, or infrastructure addition was made. Invalid or unavailable formatting is safe but can leave the original layout unchanged. No live Gemini benchmark was run after this change; test coverage verifies the compact layout schema and fallback path without claiming provider latency improvements.

## Rollout and rollback

Deploy the backend and frontend feature branches together so the editor requests content through the selected-version endpoint. Apply migration `0041_account_ai_preferences` before deploying this version. Keep `PERFORMANCE_TIMING_ENABLED=false` unless collecting timings. No new workers or paid services are required. Use the current feature branch deployment process and keep both repositories on their performance branches; do not merge to `main` as part of this change.

To roll back, redeploy the prior backend and frontend revisions together. Leave the preference table in place; the prior application ignores it, and dropping it would erase administrator consent choices. No document or template content restoration is required. The commits for earlier increments are `728a492` (backend history API) and `b2deada` (frontend selected-version loading); subsequent phase commits are listed in the implementation report.

## Benchmarking

Collect a warm-service baseline and post-change timings with the same account, template and network path. Request a page of 10 custom template versions and inspect the single `Server-Timing` header: the metadata list should report zero `drive_download` calls. Then request one version detail and verify that only the selected version is loaded. For preview/prepare routes, compare `content_resolve_calls` with `drive_download_calls` and check that repeated resolution within one request does not trigger another download. Do not compare overlapping nested timings as additive values.

For document UI checks, open an original document and confirm the editor becomes usable before version history finishes; open the Versions panel to fetch deleted history; switch to the formatted tab to load formatted content; switch documents quickly and confirm old responses do not replace the current document. Also test opening a template, changing versions, and saving a draft.

Production database location, region, plan and connection-pool settings are unchanged. Continue using an internal database URL and colocating backend/database resources when deployment configuration already supports it; do not migrate databases or purchase infrastructure as part of this change.
