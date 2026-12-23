# Gemini quota management

Gemini quota applies to the configured Google project. Every DocsBee worker connected to the same database uses the same project and model cooldowns. Separate environments with different databases maintain independent cooldowns even if their Gemini project ID is identical. [Google Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)

Revision `0049_gemini_call_state` adds one table after `0048_expense_categories`. Its primary key is `(scope, target)`. Quota rows hold the time of the admitted attempt, cooldown expiry, quota classification, retry-hint reliability, and the token and expiry of a recovery probe. The project-wide target uses an empty model key. Case-template analysis uses a separate scope for its existing per-version duplicate protection. These rows contain neither API credentials nor document content.

Healthy and already-cooling quota checks use one indexed read per candidate. A quota response updates state atomically in a short transaction. When a cooldown expires, one worker gets the recovery lease for that model or project. Recording a newer cooldown fences older responses. Lease expiry permits recovery after a process exits or an outbound request is cancelled. A burst admitted just before the first 429 can still reach Google. The app releases database connections before provider calls. With the flag off, provider requests skip shared quota queries. After migration, the case-template analysis lease still protects concurrent preparation. A pre-migration database with the flag off uses process-local case-template deduplication and the existing final snapshot and row-lock check.

In 200 healthy checks against disposable loopback PostgreSQL 17 with the application connection pool, the admission check and no-op completion took 2.62 ms median and 3.20 ms p95. The run recorded one application SQL statement per check and zero retained connections. Deployment latency will depend on database and pool conditions.

## Model and timeout policies

| Operation | Default models in order | Budget with example timeouts |
| --- | --- | --- |
| Case draft formatting | 3.8 Flash, 3.6 Flash, 3.5 Flash-Lite | 490 seconds within the 750-second browser timeout |
| Document formatting and general drafting | 3.8 Flash, 3.6 Flash, 3.5 Flash-Lite | 490 seconds for formatting, up to 670 for drafting or formatting with correction |
| Full legal drafting and continuation | 3.8 Flash, 3.6 Flash | Up to 610 seconds within the 750-second browser timeout |
| Template document layout and reusable-template formatting | 3.8 Flash, 3.6 Flash, 3.5 Flash-Lite | Up to 490 seconds for template documents. Reusable-template AI formatting has a 170-second cap within its 180-second browser timeout |
| Standalone template field analyzer | 3.5 Flash-Lite, 3.6 Flash, 3.8 Flash | Up to 300 seconds |
| Primary and supporting case template preparation | 3.5 Flash-Lite, 3.6 Flash | 30 seconds with time reserved for the 3.6 Flash fallback |
| Reviewer-only system template translation | 3.8 Flash | 60 seconds within the 90-second browser timeout |

The template workspace's 150-second browser timeout applies to saving and activating a draft. That route calls `save_and_activate`, which performs no Gemini analysis. Standalone analysis has its own deadline. Render's documented web-service HTTP time limit exceeds these budgets. Confirm any additional proxy and cold-start allowances during a later, authorized staging test. [Render web request limits](https://render.com/docs/render-vs-vercel-comparison#long-running-requests-and-jobs)

The default attempt ceiling is five across initial, correction, and fallback calls. Shorter model lists and the operation's retry rules can impose a lower ceiling. The scheduler advances immediately past quota failures and active cooldowns. Brief transient retries retain the existing timeout and 5xx behavior within the overall deadline. Quota hints may be longer than a user request and are recorded as cooldowns.

## Configuration, deployment, and rollback

Use the values in the environment examples. For an authorized rollout, apply the migration before setting `GEMINI_QUOTA_MANAGEMENT_ENABLED=true`. Set `GEMINI_QUOTA_PROJECT_ID` to the Google project ID or number used by the existing API key. Use the same ID on all workers sharing the database. Start with 60 seconds for temporary cooldowns, 30 seconds for unknown cooldowns, five maximum attempts, and the shipped model orders and budgets. Daily request quota uses the next Pacific midnight or a later provider hint.

1. In an authorized staging environment, check the Alembic head and apply `0049_gemini_call_state` with quota management off. Run the formatting, field preparation, and manual-flow smoke tests against synthetic content.
2. Deploy the compatible frontend and backend, then enable the flag on the backend after database migration and staging verification. The frontend reads the standard request reference and any reliable `Retry-After` header.
3. Check `gemini_attempt`, `gemini_model_skipped`, and `gemini_operation` entries by request ID. Compare `gemini_quota` and total request duration in Server-Timing with the flag off and on. Verify controlled AI errors and manual case creation if the database quota store becomes unavailable.
4. For rollback, set the flag to false on all workers. This stops shared quota checks and quota-driven fallback, while retaining operation limits and manual workflows. If the application must be rolled back further, use a rollback build that includes migration 0049 so the automatic Alembic startup can resolve the database revision. Keep the additive table in place. Reserve schema downgrade for an explicitly authorized rollback that also accounts for applications using the table.

## Manual verification checklist

Use a local or explicitly authorized staging environment, disposable case and template records, and synthetic documents. Use configured provider fixtures for repeatable HTTP failures and timing tests.

1. Create a case draft with paragraphs, a numbered list, and an embedded image. Inject a 429 from the primary, a second 429 from the first fallback, and a valid final response. Confirm that formatting succeeds, the original and earlier formatted contents are kept independently until a validated replacement arrives, and the formatting request creates no records.
2. Exhaust the eligible models. Confirm the original remains editable, the correct friendly error and reference appear, and timing appears only for a reliable retry hint. Double-click Format and Create Case while formatting runs. Confirm one formatting request, no concurrent case submission, and restored controls when the request ends. Create the case from the original and confirm it appears once with the intended document. Repeat with an existing unverified formatted version and use the existing discard flow before creating from the original.
3. Repeat with a timeout, an invalid response, and an authentication or safety rejection. Confirm the editor recovers and auth or safety rejection triggers no fallback. Confirm an operation can retry after expiry and that two users sharing the project skip a cooling model.
4. Format a reusable template with tables and placeholders. Compare visible wording, blank markers, table structure, and placeholder keys. Prepare primary and supporting templates with cached fields, with declared fields, and with Gemini analysis. Review repeated anchor positions, roles, and the 30-second case deadline.
5. Generate and continue a legal draft in each language below. Compare primary and fallback output with an independent bilingual legal reviewer. Check each source fact and supplied number against the draft. Confirm missing information remains visibly marked, continuation uses only supplied answers, and truncated or safety-blocked output cannot be saved as a successful AI draft. Keep Flash-Lite outside full legal drafting until these checks pass in all three languages and model qualification is approved.
6. With a format request in progress, navigate away from and return to the document editor. Verify the background result, original content, unsaved-change protection, review and verification, and formatted version history. Test a document backed by Drive and one using database fallback. Exercise a simulated Drive failure and confirm the existing backup path.

| Language | Synthetic intake for legal draft and continuation testing |
| --- | --- |
| English | Mira Sample delivered 12 sample folders to Arun Example on 12 June 2026. The fictional invoice TEST-104 lists ₹24,000. Arun paid ₹9,000 on 20 June 2026. Mira requests payment of the outstanding recorded amount. The delivery address is missing. Supply “Unit Test 4, Example Street” during continuation. |
| Marathi | मीरा नमुना यांनी १२ जून २०२६ रोजी अरुण उदाहरण यांना १२ नमुना फोल्डर दिले. काल्पनिक चलन TEST-104 मध्ये ₹२४,००० नमूद आहेत. अरुण यांनी २० जून २०२६ रोजी ₹९,००० दिले. मीरा उर्वरित नोंदवलेली रक्कम मागतात. वितरणाचा पत्ता दिलेला नाही. पुढील टप्प्यात “चाचणी कक्ष ४, उदाहरण मार्ग” द्या. |
| Hindi | मीरा नमूना ने १२ जून २०२६ को अरुण उदाहरण को १२ नमूना फ़ोल्डर दिए। काल्पनिक चालान TEST-104 में ₹२४,००० दर्ज हैं। अरुण ने २० जून २०२६ को ₹९,००० दिए। मीरा दर्ज बकाया राशि की माँग करती हैं। वितरण का पता उपलब्ध नहीं है। अगले चरण में “परीक्षण कक्ष ४, उदाहरण मार्ग” दें। |

Record pass or fail for each language and model on factual coverage, party roles, numbers and date script, legal meaning, placeholder handling, formatting, and completeness. A newly invented amount, statute, allegation, deadline, or remedy is a failure even if the layout is otherwise acceptable.
