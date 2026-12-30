# DocsBee validation coverage

The audit lists 178 operations across 147 paths. OpenAPI declares 177 operations. One additional scheduled job route is excluded from the public schema. Required and omittable refer to presence. Nullable types accept null. The model index includes nested objects, arrays, multipart payloads, and declared bounds. A service can require additional information for a specific action. Access checks can run before input validation.

Each UI entry identifies the feature that consumes the operation or the closest review surface. Mappings are at feature level. Direct test markers identify targeted requests through TestClient. The HTTP columns below record the requests actually made against each route. See the frontend matrix for individual controls and identity forms.

## Release checks

Testing used local FastAPI and PostgreSQL 17 with disposable databases, migrations through head, and synthetic users. The account fixture supplied identities, membership, directory data and roles. Application access checks and storage ran locally. External delivery was disabled. Identity-service writes, actual provider responses and scheduler execution remain outside this run.

- **Passed.** Pytest finished with 979 passing tests, 3 passing subtests, 0 failures and 0 skips in 204.16 seconds. This includes OpenAPI, error contracts, authorization, payment and storage integration tests. The previous baseline had 957 tests and 3 subtests.
- **Passed after repair.** The 178-operation loopback sweep made 759 requests. One concurrent first preferences read returned 503. A forced two-reader PostgreSQL test reproduced the unique-key failure. After the fix both sessions saw one row and ten parallel first HTTP reads returned 200. The initial sweep has 758 expected responses plus this resolved failure. The table includes follow-up requests.
- **Passed.** The targeted HTTP table reports 522 scenario checks including repeats, races and corrected checks. The rows use synthetic identifiers and omit request contents. Counts describe this evidence set and exclude exploratory calls, superseded fixtures, browser traffic and the operation sweep. The two custom-template lifecycle assertions originally expected 200. Both routes declare and returned 204. Independent archive and restore checks confirmed the contract and subsequent read. Unmanaged draft lookup returned 404 until the managed query option was supplied.
- **Passed.** Of 54 operations with bodies, malformed JSON and incorrect media type each produced 54 validation responses at 422. JSON null produced 53 at 422 and one missing-document 404. Empty objects produced 44 at 422, eight missing-resource 404s and two 200s. The sweep also produced 119 path and 34 query rejections at 422. Across 176 anonymous requests there were 173 denials at 401, two health responses at 200 and one OAuth redirect at 307. A separate root probe returned 200.
- **Passed.** The limited user received 57 denials at 403, 31 hidden or missing records at 404, 45 validation rejections at 422 and one own-preference update at 200. Four additional limited operations split evenly between 403 and 200. Assignment visibility can persist while another case still grants access. Removing the last grant denied access. Configure a managed draft lookup explicitly when testing the editor.
- **Passed.** Reviewed all changes against origin/main, including the error handlers, Pydantic boundaries, permission checks, transactions and exception paths. The branch adds no dependency or migration. No confirmed critical or high regression remains from this review. No unexplained HTTP 500 occurred in the final checks.

## Route-specific expectations

| Module and endpoint | Role and method | Expected behavior | Observed result | Status and boundary |
| --- | --- | --- | --- | --- |
| Preferences, PUT /api/preferences/ | Admin, HTTP read after a language change | Omitted values preserve the user settings | {} returned 200 and retained the changed language. A limited user could change their own settings. | Passed. Empty updates are allowed. |
| Employee preferences, client and case PATCH, document PUT | Admin, HTTP against existing records | Omission keeps existing record data | Each empty update returned 200. Selected saved fields matched after re-read. | Passed. Timestamps can advance. |
| Reminder settings, PUT /api/payments/settings | Admin, HTTP with non-default offsets followed by {} and GET | PUT replaces all five options from request defaults | 200. Dashboard on, email and WhatsApp off, offsets [-7,-3,0,1,7], send time 10:00. Re-read matched. | Passed. Omitted options reset to defaults. |
| Document format and export | Admin, HTTP with a visible document | Format accepts omitted options. DOCX needs nonHTML. | Empty and null options reached provider readiness at 503. Omitted HTML gave 422 at body.content. Blank HTML also returned 422 and valid HTML returned 200. | Mocked formatting. Passed local DOCX export. |
| Document versions | Admin, HTTP create, update, reactivate, trash, restore and purge | A version requires content. Rejection preserves the prior body. | {} gave 422 on create and replace with retained content. Valid replacement and lifecycle operations succeeded. | Passed. Synthetic records only. |
| Case template preview and creation | Admin, authenticated HTTP | Reject invalid submitted dates at the schema key. Allow an incomplete draft. Require completion before finalization. | Both invalid dates returned 422 at body.template.values.details.test_date. Draft and valid finalization succeeded. | Passed. Repeating row indices and maximum key length covered by regression tests. |
| Custom templates | Admin and reviewer, HTTP | Reject self-review, missing rejection notes and premature publication. Require a reusable source for a revision. | Approved and published after resubmission. Legacy fixture revision returned 409. Missing default system template returned 404. Archive and restore both returned 204. | Passed. Reusable-source revision success remains unverified. |
| Payments, charges and expenses | Admin and limited staff, HTTP | Reject invalid precision, over-allocation and cross-record references | 422 for zero or excess allocation. Valid allocation returned 200, replay returned 409. Denied writes returned 403. | Passed. No reminder or receipt was delivered. |
| Supporting files and audio | Admin and limited staff, multipart HTTP and TestClient | Reject missing, empty, unsupported, oversized, spoofed or inaccessible input before use | 400 or 413 for empty by route, 413 for oversized, 415 for mismatches, 422 for blank language. Allowed attachment downloaded after creation. | Passed header checks. Mocked provider rejection returned 400. Full media decoding and Drive backup are blocked. |
| API errors | All fixture roles, HTTP and TestClient | Preserve success, code, message, data, detail, errors and request_id. Omit raw sensitive input. | Checked response keys, safe locations, issue type and message, nested indexes, duplicate phone 409, malformed JSON, 400, 401, 403, 404, 413, 415 and 422. | Passed. The 429 cooldown envelope used a test double. Live throttling is blocked. |
| Identity, Drive and internal jobs | Anonymous, limited user and disabled scheduler, HTTP | Protect account routes, handle missing callback state and refuse disabled jobs | Missing callback redirected locally with 307. Disconnected backup returned 409. Disabled job returned the expected 503 envelope. | Mocked identity. Blocked provider round trip, delivery, live jobs and credential verification. |

## Concurrency and review findings

| Severity and owner | Method and expected behavior | Result and status | Limitation |
| --- | --- | --- | --- |
| High, financial integrity | Admin parallel HTTP on one key, competing allocations and post-timeout replay. Expect one credit per key and no over-allocation. | Passed. Five calls produced 201 and four 409s, with one transaction. Competing balance writes gave 201 and 422. Replay after an interrupted response gave 409. Expired write gave 401, then 201 on authenticated retry. | Browser submit guards complement server idempotency. A new key represents a separate operation. |
| High, account isolation | Staff, restricted, expired and second organization against existing and nested resources. Expect only assigned access. | Passed. Read-only shares denied editing. Revoke and reassignment removed access once the last grant ended. Unauthorized payments and assignments stayed blocked. | Membership and employee state used local fixtures. |
| Medium, simultaneous edits | Admin, competing HTTP writes to the same client and document version. Preserve existing last-write-wins. | Passed under the approved contract. Client edits both returned 200. Two writes to the same document version both returned 200. The saved HTML was one complete submission. | The final writer replaces the earlier edit. A 200 response does not guarantee the edit survives another save. There is no stale-version conflict signal. |
| Medium, initialization and duplicate writes | Force a first-read collision, simultaneous normalized phone creates and independent case inserts | Fixed and passed. The settings race recovered the persisted row. Four competing client creates produced one 201 and three 409s. Independent case submissions all returned 201. | Independent case retries can create distinct cases. No automatic write retry was added. |
| Medium, file and error boundaries | HTTP and unit tests for false audio headers, declared file mismatches, nested fields, unsafe diagnostics and duplicate contacts | Fixed and passed. Invalid uploads stopped before processing, invalid addresses returned 422 and duplicate contact fields kept 409. Provider exceptions used fixed public messages. | File signatures check container identity. Provider success, full media quality and external error logging remain unverified. |
| Low, validation feedback | Browser and unit tests for nested field locations and correction | Passed with the paired frontend. Body prefixes, repeated fields and indexed payment paths map to controls. | General service failures retain form-level feedback. |

## Reading the endpoint matrix

Each row names its module, method, route, expected schema and business checks. The original status describes code review. The last columns show HTTP outcomes on loopback. Anonymous means no credentials. Path and query use invalid identifiers or constraints. Read and body probes use an administrator with a missing resource where relevant. Limited means a restricted staff fixture. Targeted lists the additional observed statuses by role. Each status applies only to its probe. A 404 for a nonexistent UUID checks lookup behavior. Success on a populated record requires separate evidence. Mocked marks provider boundaries. Blocked marks the disabled scheduler. Passed covers the recorded contract probes only. The focused table identifies the remaining live integration gaps.

## Endpoint matrix

| Module | Method and path | React surface | Required | Omittable | Existing checks and changes | Gap and verification action | Status | Observed fixture HTTP | Verification |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| employees | GET /api/employees/{employee_id}/workload | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted limited 403, admin 200/404 | Passed |
| employees | POST /api/employees/{employee_id}/reassign | EmployeeManage | path employee_id string format=uuid; body Transfer | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 200/404/422, limited 403 | Passed |
| employees | GET /api/employees/{employee_id}/preferences | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200/404, limited 403 | Passed |
| employees | PATCH /api/employees/{employee_id}/preferences | EmployeeManage | path employee_id string format=uuid; body EmployeePreferencesUpdate | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 403; Targeted admin 200/404/422, limited 403 | Passed |
| employees | GET /api/employees/activity | EmployeeActivity | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 200/422 | Passed |
| employees | GET /api/employees/{employee_id}/deletion-readiness | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted limited 403, other 404, admin 200/404 | Passed |
| employees | POST /api/employees/{employee_id}/prepare-deletion | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema and service review | anonymous 401; invalid path 422; limited 403; Targeted admin 403 | Passed |
| employees | GET /api/employees/{employee_id}/deletion-authorization | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| employees | POST /api/employees/{employee_id}/recover-assignments | EmployeeManage | path employee_id string format=uuid | - | Tenant and transfer constraints, preference schema | Check transfer, deactivated recipients and cross-account denial with seeded users. | Schema and service review | anonymous 401; invalid path 422; limited 403 | Passed |
| payments | POST /api/payments/fees | ChargeForm | body FeeCreate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/404/422 | Passed |
| payments | POST /api/payments/transactions | RecordPaymentForm, PaymentHistory | body PaymentCreate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/201, 409 x4/201, 422/409/422, expired 401, limited 403, employee 403, other 404 | Passed |
| payments | GET /api/payments/transactions | RecordPaymentForm, PaymentHistory | - | query client_id string format=uuid or null; query page integer minimum=1; query page_size integer minimum=1 maximum=100; query case_id string format=uuid or null | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 422 | Passed |
| payments | GET /api/payments/summary | PaymentPanel, PaymentHistory | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | No declared data parameters | anonymous 401; admin GET 200; Targeted limited 403 | Passed |
| clients | GET /api/clients/{client_id}/payments | PaymentPanel, PaymentHistory | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| cases | GET /api/cases/{case_id}/payments | PaymentPanel, PaymentHistory | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| cases | POST /api/cases/{case_id}/hearings | PaymentHistory | path case_id string format=uuid; body HearingCreate | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | GET /api/cases/{case_id}/hearings | PaymentHistory | path case_id string format=uuid | query page integer minimum=1 | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| cases | PATCH /api/cases/{case_id}/hearings/{hearing_id} | PaymentHistory | path case_id string format=uuid; path hearing_id string format=uuid; body HearingUpdate | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/payments/confirm-completion | PaymentPanel, PaymentHistory | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; limited 403; Targeted admin 409 | Passed |
| payments | POST /api/payments/expenses | ChargeForm | body ExpenseCreate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/422, limited 403 | Passed |
| payments | GET /api/payments/expenses | ChargeForm | - | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| clients | GET /api/clients/{client_id}/expenses | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | query page integer minimum=1 | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| cases | GET /api/cases/{case_id}/expenses | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | query page integer minimum=1 | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| payments | POST /api/payments/transactions/{transaction_id}/reverse | RecordPaymentForm, PaymentHistory | path transaction_id string format=uuid; body ReversePayment | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | POST /api/payments/transactions/{transaction_id}/allocate-credit | RecordPaymentForm, PaymentHistory | path transaction_id string format=uuid; body CreditAllocate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 200/409/422 | Passed |
| payments | POST /api/payments/adjustments | PaymentTargets | body FeeAdjustmentCreate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | GET /api/payments/adjustments | PaymentTargets | query fee_agreement_id string format=uuid | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 422; Targeted admin 200 | Passed |
| payments | GET /api/payments/targets | PaymentTargets, AllocationPicker | query client_id string format=uuid | query case_id string format=uuid or null; query kind string pattern=^(fee&#124;expense)$; query page integer minimum=1; query all_fees boolean | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 422; Targeted admin 200 | Passed |
| payments | GET /api/payments/collections | PaymentPanel, PaymentHistory | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | No declared data parameters | anonymous 401; admin GET 200; Targeted admin 200 | Passed |
| payments | GET /api/payments/client-balances | PaymentPanel, PaymentHistory | - | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| payments | GET /api/payments/upcoming | PaymentPanel, PaymentHistory | - | query page integer minimum=1; query days integer minimum=0 maximum=365 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| payments | GET /api/payments/overdue | PaymentPanel, PaymentHistory | - | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| payments | POST /api/payments/transactions/{transaction_id}/receipt | RecordPaymentForm, PaymentHistory | path transaction_id string format=uuid | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Changed, isolated payment tests | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| payments | GET /api/payments/receipts/{receipt_id} | ReceiptActions | path receipt_id string format=uuid | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200, other 404 | Passed |
| payments | GET /api/payments/receipts/{receipt_id}/download | ReceiptActions | path receipt_id string format=uuid | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| payments | GET /api/payments/receipts/{receipt_id}/email-history | ReceiptActions | path receipt_id string format=uuid | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| payments | POST /api/payments/receipts/{receipt_id}/send | ReceiptActions | path receipt_id string format=uuid; body ReceiptSendRequest | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | POST /api/payments/notifications/refresh | PaymentPanel, PaymentHistory | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | No declared data parameters | anonymous 401; limited action 403; Targeted admin 200 | Passed |
| payments | GET /api/payments/notifications | PaymentPanel, PaymentHistory | - | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| payments | PATCH /api/payments/notifications/read-all | PaymentPanel, PaymentHistory | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | No declared data parameters | anonymous 401; limited action 403; Targeted admin 200 | Passed |
| payments | PATCH /api/payments/notifications/{notification_id}/read | PaymentPanel, PaymentHistory | path notification_id string format=uuid | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; invalid path 422; limited 403 | Passed |
| payments | GET /api/payments/settings | ReminderSettings | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Offset boundary tests | anonymous 401; admin GET 200; Targeted admin 200 | Passed |
| payments | PUT /api/payments/settings | ReminderSettings | body ReminderSettingsRequest | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Offset boundary tests | anonymous 401; broken JSON 422; {} 200; wrong MIME 422; null 422; limited 403; Targeted admin 200/422 | Passed |
| clients | GET /api/clients/{client_id}/reminder-consent | ReminderConsent | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| clients | PUT /api/clients/{client_id}/reminder-consent | ReminderConsent | path client_id string format=uuid; body ConsentRequest | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| clients | GET /api/clients/{client_id}/reminder-consent/history | ReminderConsent | path client_id string format=uuid | query page integer minimum=1 | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| payments | POST /api/payments/reminders/email/preview | EmailReminder | body ManualReminderRequest | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | POST /api/payments/reminders/email | EmailReminder | body ManualReminderRequest | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | POST /api/payments/reminders/whatsapp | EmailReminder (channel selector) | body WhatsAppReminderRequest | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| payments | GET /api/payments/reminders/history | EmailReminder | - | query page integer minimum=1 | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 200 | Passed |
| payments | GET /api/payments/expense-categories | PaymentPanel, PaymentHistory | - | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| payments | POST /api/payments/expense-categories | PaymentPanel, PaymentHistory | body ExpenseCategoryCreate | - | Amounts, schedules, charge relationship and permission checks | Check credit and rounding against persisted balances and concurrent writes. | Schema and service review | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201 | Passed |
| templates | GET /api/templates | TemplateList, TemplateCreateForm, TemplateEditor | - | query page integer minimum=1 maximum=100000; query page_size integer minimum=1 maximum=100; query search string maxLength=255 or null; query legal_category string or null; query case_type string or null; query template_kind primary / supporting or null; query template_scope system / custom or null; query language_code string or null; query include_managed boolean; query preferred_case_type string maxLength=100 or null | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Direct parameter and 401 tests | anonymous 401; invalid query 422; admin GET 200; Targeted admin 422 | Passed |
| templates | POST /api/templates | TemplateList, TemplateCreateForm, TemplateEditor | body TemplateCreate | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/422, limited 403 | Passed |
| templates | GET /api/templates/default | TemplateList, TemplateCreateForm, TemplateEditor | query legal_category string; query case_type string | query language_code string | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; admin GET 422; Targeted admin 404 | Passed |
| templates | GET /api/templates/trash | TrashPage | - | query page integer minimum=1 maximum=100000; query page_size integer minimum=1 maximum=100 | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| templates | GET /api/templates/{template_id} | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | query include_managed boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200, other 404 | Passed |
| templates | PATCH /api/templates/{template_id} | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplateUpdate | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 200 | Passed |
| templates | DELETE /api/templates/{template_id} | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 204 | Passed |
| templates | GET /api/templates/{template_id}/versions | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | query page integer minimum=1 maximum=100000; query page_size integer minimum=1 maximum=100; query language_code string or null; query include_managed boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| templates | POST /api/templates/{template_id}/versions | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplateVersionCreate | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/422 | Passed |
| templates | GET /api/templates/{template_id}/versions/{version_id} | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | query include_managed boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| templates | PUT /api/templates/{template_id}/versions/{version_id} | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid; body TemplateVersionCreate | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 200 | Passed |
| templates | DELETE /api/templates/{template_id}/versions/{version_id} | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403 | Passed |
| templates | POST /api/templates/{template_id}/versions/{version_id}/submit | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | query system boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| templates | POST /api/templates/{template_id}/versions/{version_id}/review | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid; body TemplateReviewRequest | query system boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted employee 200, admin 403/422 | Passed |
| templates | POST /api/templates/{template_id}/versions/{version_id}/publish | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | query system boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 200/409 | Passed |
| templates | POST /api/templates/{template_id}/preview | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplatePreviewRequest | query include_managed boolean | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 422 | Passed |
| templates | GET /api/templates/{template_id}/languages | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| templates | POST /api/templates/{template_id}/translate | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplateTranslationRequest | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| templates | PUT /api/templates/{template_id}/workspace | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplateWorkspaceSave | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| templates | POST /api/templates/{template_id}/format | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid; body TemplateFormatRequest | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Mocked |
| templates | POST /api/templates/{template_id}/versions/{version_id}/revision | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 409 | Passed |
| templates | POST /api/templates/{template_id}/restore | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 204 | Passed |
| templates | POST /api/templates/{template_id}/versions/{version_id}/restore | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403 | Passed |
| templates | DELETE /api/templates/{template_id}/permanent | TemplateList, TemplateCreateForm, TemplateEditor | path template_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403 | Passed |
| templates | DELETE /api/templates/{template_id}/versions/{version_id}/permanent | TemplateVersionActions | path template_id string format=uuid; path version_id string format=uuid | - | Selection, language normalization or schema validation in service | Verify schema changes, dynamic rows and version permissions in a live workspace. | Schema reviewed | anonymous 401; invalid path 422; limited 403 | Passed |
| cases | GET /api/cases/performance | CasePerformance | - | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| cases | PATCH /api/cases/{case_id}/outcome | CasePerformance | path case_id string format=uuid; body CaseOutcomeUpdate | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 200/422 | Passed |
| cases | GET /api/cases | CaseCreationForm, RecordForm, CasesPage | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100; query search string maxLength=255 or null; query status pending / active / on_hold / closed or null; query archived active / archived / all | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 422 | Passed |
| clients | POST /api/clients/{client_id}/cases | CaseCreationForm | path client_id string format=uuid; body CaseCreationRequest | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/201 x3/404/422 | Passed |
| clients | GET /api/clients/{client_id}/cases | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100; query search string maxLength=255 or null; query status pending / active / on_hold / closed or null; query archived active / archived / all | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403; Targeted employee 404 | Passed |
| clients | POST /api/clients/{client_id}/cases/draft-format | CaseCreationForm | path client_id string format=uuid; body CaseDraftFormatRequest | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| clients | POST /api/clients/{client_id}/cases/template-prepare | CaseCreationForm | path client_id string format=uuid; body CaseCreationRequest | query method string const=ai | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| clients | POST /api/clients/{client_id}/cases/template-preview | CaseCreationForm | path client_id string format=uuid; body CaseCreationRequest | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 422 | Passed |
| cases | GET /api/cases/{case_id} | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted employee 200, other 404, limited 403, admin 200 | Passed |
| cases | PATCH /api/cases/{case_id} | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid; body CaseUpdate | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 403; Targeted admin 200/422, employee 403, other 404, limited 403, expired 401 | Passed |
| cases | POST /api/cases/{case_id}/archive | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| cases | POST /api/cases/{case_id}/restore | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| cases | GET /api/cases/{case_id}/documents | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| cases | GET /api/cases/{case_id}/assignments | ClientDetailPage, CaseCreationForm | path case_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| cases | PUT /api/cases/{case_id}/assignments/{user_id} | ClientDetailPage, CaseCreationForm | path case_id string format=uuid; path user_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; limited 403; Targeted admin 204 | Passed |
| cases | DELETE /api/cases/{case_id}/assignments/{user_id} | ClientDetailPage, CaseCreationForm | path case_id string format=uuid; path user_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 204 | Passed |
| cases | GET /api/cases/{case_id}/template-details | CaseCompletionPanel | path case_id string format=uuid | - | Selection, language normalization or schema validation in service | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| cases | PATCH /api/cases/{case_id}/template-details | CaseCompletionPanel | path case_id string format=uuid; body CaseTemplateDetailsUpdate | - | Selection, language normalization or schema validation in service | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/template-refresh | CaseCompletionPanel | path case_id string format=uuid; body TemplateRefreshRequest | - | Selection, language normalization or schema validation in service | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/finalize | CaseCreationForm, RecordForm, CasesPage | path case_id string format=uuid | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; limited 403 | Passed |
| cases | GET /api/cases/{case_id}/supporting-templates | CaseDocumentCreator | path case_id string format=uuid | query page integer minimum=1 maximum=100000; query page_size integer minimum=1 maximum=100; query language_code string minLength=2 maxLength=35 or null; query template_scope system / custom or null; query search string maxLength=255 or null | Selection, language normalization or schema validation in service | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| cases | POST /api/cases/{case_id}/supporting-documents/prepare | CaseDocumentCreator | path case_id string format=uuid; body SupportingDocumentPreviewRequest | query method string const=ai | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/supporting-documents/preview | CaseDocumentCreator | path case_id string format=uuid; body SupportingDocumentPreviewRequest | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/supporting-documents | CaseDocumentCreator | path case_id string format=uuid; body SupportingDocumentCreateRequest | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| cases | POST /api/cases/{case_id}/blank-documents | CaseDocumentCreator | path case_id string format=uuid; body BlankCaseDocumentRequest | - | Wizard, date ordering, assigned lawyers and client scope | Exercise wizard navigation, conditional draft and finalization and archive conflicts. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/422 | Passed |
| clients | GET /api/clients/{client_id}/files | SupportingFiles | path client_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100; query archived active / archived / all; query case_id string format=uuid or null | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| clients | POST /api/clients/{client_id}/files | SupportingFiles | path client_id string format=uuid; body Body_upload_api_clients__client_id__files_post | - | 25 MB, signatures, client and case checks, field locations | Check membership, archived client and duplicate actions with an authenticated account. | Changed, suite | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 415 | Passed |
| clients | GET /api/clients/{client_id}/files/{file_id}/download | SupportingFiles | path client_id string format=uuid; path file_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| clients | POST /api/clients/{client_id}/files/{file_id}/{action} | SupportingFiles | path client_id string format=uuid; path file_id string format=uuid; path action archive / restore | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; limited 422 | Passed |
| clients | POST /api/clients/ | RecordForm, ClientsPage, ClientDetailPage | body ClientCreate | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/409/409 x3, 201/422, limited 403, expired 401 | Passed |
| clients | GET /api/clients/ | RecordForm, ClientsPage, ClientDetailPage | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100; query search string maxLength=255 or null; query archived active / archived / all | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 422, expired 401, anonymous 401 | Passed |
| clients | GET /api/clients/{client_id} | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403; Targeted admin 200, employee 200/404, other 404, limited 403 | Passed |
| clients | PATCH /api/clients/{client_id} | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid; body ClientUpdate | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 403; Targeted admin 200/200 x2/422, employee 403, limited 403, other 404, expired 401 | Passed |
| clients | POST /api/clients/{client_id}/archive | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| clients | POST /api/clients/{client_id}/restore | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 200 | Passed |
| clients | GET /api/clients/{client_id}/assignments | ClientDetailPage, CaseCreationForm | path client_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| clients | POST /api/clients/{client_id}/assignments | ClientDetailPage, CaseCreationForm | path client_id string format=uuid; body ClientAssignmentCreate | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/404/409 | Passed |
| clients | DELETE /api/clients/{client_id}/assignments/{user_id} | ClientDetailPage, CaseCreationForm | path client_id string format=uuid; path user_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; limited 403; Targeted admin 204/404 | Passed |
| clients | GET /api/clients/{client_id}/documents | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403; Targeted admin 200 | Passed |
| clients | GET /api/clients/{client_id}/summary | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | - | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 403 | Passed |
| clients | GET /api/clients/{client_id}/case-lawyers | RecordForm, ClientsPage, ClientDetailPage | path client_id string format=uuid | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Record schema, normalized contact and assignments | Check membership, archived client and duplicate actions with an authenticated account. | Schema reviewed | anonymous 401; invalid path 422; invalid query 422; admin GET 404; limited 403 | Passed |
| health | GET /api/health | Service monitor | - | - | Readiness and service status | Check unhealthy dependency behavior in staging. | No declared data parameters | anonymous 200; admin GET 200 | Passed |
| health | GET /api/health/ready | Service monitor | - | - | Readiness and service status | Check unhealthy dependency behavior in staging. | No declared data parameters | anonymous 200; admin GET 200 | Passed |
| me | GET /api/me | App, ProfilePage | - | - | Identity dependency | Verify expired sign-in state. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| documents | GET /api/documents/legal-catalog | DocumentPage, RichTextEditor | - | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| documents | POST /api/documents/{document_id}/export/docx | DocumentPage, RichTextEditor | path document_id string format=uuid; body object (route dictionary) | - | Dictionary validation in route, editor and access services | Promote dictionary keys into typed schemas after checking version compatibility. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 404; Targeted admin 200/422 | Passed |
| documents | POST /api/documents/{document_id}/legal-draft-preflight | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404; Targeted admin 422 | Passed |
| documents | POST /api/documents/{document_id}/format | DocumentPage, RichTextEditor | path document_id string format=uuid | body object or null (route dictionary) | Dictionary validation in route, editor and access services | Promote dictionary keys into typed schemas after checking version compatibility. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 404; limited 404; Targeted admin 422/503; missing document 404, visible document without provider 503 | Mocked |
| documents | POST /api/documents/{document_id}/versions | DocumentPage, RichTextEditor | path document_id string format=uuid; body object (route dictionary) | - | Dictionary validation in route, editor and access services | Promote dictionary keys into typed schemas after checking version compatibility. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 404; Targeted admin 200/422 | Passed |
| documents | GET /api/documents/{document_id}/versions | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404 | Passed |
| documents | PUT /api/documents/{document_id}/versions/{version_id} | DocumentPage | path document_id string format=uuid; path version_id string format=uuid; body object (route dictionary) | - | Dictionary validation in route, editor and access services | Promote dictionary keys into typed schemas after checking version compatibility. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 404; Targeted admin 200 x2/422, other 404 | Passed |
| documents | GET /api/documents/{document_id}/versions/{version_id} | DocumentPage | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404; Targeted admin 200/404 | Passed |
| documents | DELETE /api/documents/{document_id}/versions/{version_id} | DocumentPage | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | POST /api/documents/{document_id}/versions/{version_id}/backup | DocumentPage | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404 | Passed |
| documents | PATCH /api/documents/{document_id}/active-version/{version_id} | DocumentPage, RichTextEditor | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | POST /api/documents/ | DocumentPage, RichTextEditor | body DocumentCreate | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/422, other 404 | Passed |
| documents | GET /api/documents/ | DocumentPage, RichTextEditor | - | query scope string pattern=^(my&#124;shared&#124;shared_by_me)$; query page integer minimum=1; query page_size integer minimum=1 maximum=100; query search string maxLength=200 or null; query legal_category string maxLength=80 or null; query document_type string maxLength=100 or null; query case_id string format=uuid or null | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 200/422 | Passed |
| documents | GET /api/documents/unassociated | DocumentPage, RichTextEditor | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100; query search string maxLength=200 | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| documents | GET /api/documents/trash | TrashPage | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| documents | GET /api/documents/version-trash | DocumentPage, RichTextEditor | - | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| documents | POST /api/documents/{document_id}/restore | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | DELETE /api/documents/{document_id}/permanent | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| documents | GET /api/documents/{document_id}/version-trash | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404 | Passed |
| documents | POST /api/documents/{document_id}/versions/{version_id}/restore | DocumentPage | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | DELETE /api/documents/{document_id}/versions/{version_id}/permanent | DocumentPage | path document_id string format=uuid; path version_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | GET /api/documents/sharing-summary | DocumentPage, RichTextEditor | - | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | No declared data parameters | anonymous 401; admin GET 200 | Passed |
| documents | POST /api/documents/{document_id}/backup | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404 | Passed |
| documents | GET /api/documents/{document_id} | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404; Targeted admin 200, other 404, employee 200/404, limited 404 | Passed |
| documents | PUT /api/documents/{document_id} | DocumentPage, RichTextEditor | path document_id string format=uuid; body DocumentUpdate | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 404; wrong MIME 422; null 422; limited 404; Targeted admin 200/422, other 404, employee 403/404, limited 404 | Passed |
| documents | DELETE /api/documents/{document_id} | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404; Targeted admin 200, limited 403, expired 401 | Passed |
| documents | POST /api/documents/{document_id}/shares | DocumentPage, RichTextEditor | path document_id string format=uuid; body DocumentShareCreate | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 201/404/409 | Passed |
| documents | GET /api/documents/{document_id}/shares | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404 | Passed |
| documents | POST /api/documents/{document_id}/edit-requests | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; limited 404; Targeted admin 403 | Passed |
| documents | PATCH /api/documents/{document_id}/edit-requests/{target_user_id} | DocumentPage, RichTextEditor | path document_id string format=uuid; path target_user_id string format=uuid; body EditRequestDecision | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| documents | DELETE /api/documents/{document_id}/shares/{target_user_id} | DocumentPage, RichTextEditor | path document_id string format=uuid; path target_user_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404; Targeted admin 200 | Passed |
| documents | GET /api/documents/{document_id}/association | DocumentPage, RichTextEditor | path document_id string format=uuid | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404; Targeted admin 200 | Passed |
| documents | PUT /api/documents/{document_id}/association | DocumentPage, RichTextEditor | path document_id string format=uuid; body DocumentAssociation | - | Editor limits, document access and version service | Verify association permissions, large HTML, concurrent versions and recovery. | Schema and service review | anonymous 401; invalid path 422; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422 | Passed |
| transcriptions | POST /api/transcriptions/ | VoiceDictation, BrowserSpeechPage | body Body_transcribe_audio_api_transcriptions__post | query language string minLength=2 maxLength=10 or null | 25 MB, nonempty, media type, file location | Verify actual provider accepts each supported audio container. | Changed, direct negative tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 400/415/422 | Mocked |
| google-drive | GET /api/google-drive/connect | ProfilePage, DriveReauthDialog | - | query recovery boolean | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 401; limited 200 | Mocked |
| google-drive | GET /api/google-drive/callback | OAuth redirect | - | query code string or null; query state string or null; query error string or null | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 307; callback absent 307 | Mocked |
| google-drive | GET /api/google-drive/retention-notices | ProfilePage, DriveReauthDialog | - | query page integer minimum=1 maximum=100000 | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| google-drive | POST /api/google-drive/retention-notices/refresh | ProfilePage, DriveReauthDialog | - | - | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | No declared data parameters | anonymous 401; limited action 200 | Passed |
| google-drive | PATCH /api/google-drive/retention-notices/read-all | ProfilePage, DriveReauthDialog | - | - | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | No declared data parameters | anonymous 401; limited action 200 | Passed |
| google-drive | PATCH /api/google-drive/retention-notices/{notice_id}/read | ProfilePage, DriveReauthDialog | path notice_id string format=uuid | - | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| google-drive | GET /api/google-drive/status | ProfilePage, DriveReauthDialog | - | query verify boolean | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 401; admin GET 200 | Mocked |
| google-drive | DELETE /api/google-drive/disconnect | ProfilePage, DriveReauthDialog | - | - | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | No declared data parameters | anonymous 401; limited 200 | Mocked |
| google-drive | POST /api/google-drive/backup-pending | ProfilePage, DriveReauthDialog | - | query manual boolean | Account state, consent and provider checks | Verify callback, expiry and reconnect using authorized provider fixtures. | Schema reviewed | anonymous 401; limited 409 | Mocked |
| recordings | GET /api/recordings | AudioPage, BrowserSpeechPage | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200; Targeted admin 422 | Passed |
| recordings | GET /api/recordings/trash | TrashPage | - | query page integer minimum=1; query page_size integer minimum=1 maximum=100 | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid query 422; admin GET 200 | Passed |
| recordings | POST /api/recordings/{recording_id}/restore | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| recordings | DELETE /api/recordings/{recording_id}/permanent | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| recordings | POST /api/recordings/{recording_id}/backup | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| recordings | POST /api/recordings/{recording_id}/transcript/backup | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| recordings | GET /api/recordings/{recording_id}/transcript | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404 | Passed |
| recordings | GET /api/recordings/{recording_id}/content | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; admin GET 404; limited 404 | Passed |
| recordings | DELETE /api/recordings/{recording_id} | AudioPage, BrowserSpeechPage | path recording_id string format=uuid | - | Ownership and recording lifecycle | Verify media playback, retention, ownership and Drive recovery. | Schema reviewed | anonymous 401; invalid path 422; limited 404 | Passed |
| recordings | POST /api/recordings/upload | BrowserSpeechPage, DocumentPage | body Body_upload_recording_api_recordings_upload_post | query duration number minimum=0 or null; query language string minLength=2 maxLength=10 or null | 25 MB, nonempty, media type, file location | Verify media playback, retention, ownership and Drive recovery. | Changed, direct negative tests | anonymous 401; broken JSON 422; {} 422; wrong MIME 422; null 422; limited 422; Targeted admin 415/422 | Mocked |
| preferences | GET /api/preferences/ | SettingsPage, ProfilePage | - | - | Language and country patterns, flags | Check patch omission and explicit null handling against stored settings. | No declared data parameters | anonymous 401; admin GET 200; first run 503, first-read retest 10/10 at 200; Targeted admin 200, employee 200, limited 200, other 200 | Passed |
| preferences | PUT /api/preferences/ | SettingsPage, ProfilePage | body PreferencesUpdate | - | Language and country patterns, flags | Check patch omission and explicit null handling against stored settings. | Schema reviewed | anonymous 401; broken JSON 422; {} 200; wrong MIME 422; null 422; limited 200; Targeted admin 200/422 | Passed |
| root | GET / | Service discovery | - | - | No form | Smoke test the deployment root. | No declared data parameters | public 200 | Passed |
| internal | POST /api/internal/jobs/{job} | Scheduler | path job and authorized service credentials | - | Allowlisted job, enabled state and service authorization. Hidden from OpenAPI. | Verify denied access and concurrency with isolated jobs. | Reviewed in internal_jobs.py | job disabled 503 | Blocked |

## Request model index

| Model | Mandatory fields | Omittable fields | Rules |
| --- | --- | --- | --- |
| BlankCaseDocumentRequest | title | language_code | title string minLength=1 maxLength=255; language_code string minLength=2 maxLength=35 or null |
| Body_transcribe_audio_api_transcriptions__post | file | - | file string |
| Body_upload_api_clients__client_id__files_post | file | category, case_id | file string; category identity / address / certificate / agreement / evidence / other; case_id string format=uuid or null |
| Body_upload_recording_api_recordings_upload_post | file | transcript, document_id | file string; transcript string or null; document_id string format=uuid or null |
| CaseCreationRequest | case_title, case_type | payment_details, legal_category, case_number, court_name, description, status, filing_date, next_hearing_date, template, draft, initial_lawyer_ids | payment_details InitialPaymentDetails or null; legal_category string maxLength=100 or null; case_title string minLength=1 maxLength=255; case_type string minLength=1 maxLength=100; case_number string maxLength=100 or null; court_name string maxLength=255 or null; description string maxLength=20000 or null; status pending / active / on_hold / closed; filing_date string format=date or null; next_hearing_date string format=date or null; template CaseTemplateSelection or null; draft CaseDraftSelection or null; initial_lawyer_ids array[string format=uuid] maxItems=50 |
| CaseDraftFormatRequest | title, content | - | title string minLength=1 maxLength=255; content string minLength=1 maxLength=300000 |
| CaseDraftSelection | title, content | document_language, formatted_content, formatted_verified | title string minLength=1 maxLength=255; content string minLength=1 maxLength=300000; document_language string minLength=2 maxLength=35; formatted_content string maxLength=300000 or null; formatted_verified boolean |
| CaseOutcomeUpdate | outcome | outcome_date, outcome_remarks | outcome pending / won / lost / partial / settled / withdrawn / dismissed; outcome_date string format=date or null; outcome_remarks string maxLength=2000 or null |
| CaseTemplateDetailsUpdate | values | - | values object of string or boolean or integer or number or array[string] or array[object of string or boolean or integer or number or null] or null maxProperties=200 |
| CaseTemplateSelection | - | template_id, version_id, document_language, values, mode | template_id string format=uuid or null; version_id string format=uuid or null; document_language string minLength=2 maxLength=35; values object of string or boolean or integer or number or array[string] or array[object of string or boolean or integer or number or null] or null maxProperties=200; mode draft / finalize |
| CaseUpdate | - | legal_category, case_title, case_type, case_number, court_name, description, status, filing_date, next_hearing_date | legal_category string maxLength=100 or null; case_title string minLength=1 maxLength=255 or null; case_type string minLength=1 maxLength=100 or null; case_number string maxLength=100 or null; court_name string maxLength=255 or null; description string maxLength=20000 or null; status pending / active / on_hold / closed or null; filing_date string format=date or null; next_hearing_date string format=date or null |
| ClientAssignmentCreate | user_id | - | user_id string format=uuid |
| ClientCreate | first_name, last_name, phone_number | payment_details, email | payment_details InitialPaymentDetails or null; first_name string minLength=1 maxLength=100; last_name string minLength=1 maxLength=100; phone_number string minLength=1 maxLength=64; email string maxLength=255 or null |
| ClientUpdate | - | first_name, last_name, phone_number, email | first_name string minLength=1 maxLength=100 or null; last_name string minLength=1 maxLength=100 or null; phone_number string minLength=1 maxLength=64 or null; email string maxLength=255 or null |
| ConsentRequest | channel, granted, evidence | recipient | channel email / whatsapp; granted boolean; recipient string maxLength=255 or null; evidence string minLength=1 maxLength=1000 |
| CreditAllocate | request_key, allocations | - | request_key string minLength=1 maxLength=100; allocations array[AllocationCreate] minItems=1 maxItems=100 |
| AllocationCreate | amount | fee_agreement_id, expense_id | fee_agreement_id string format=uuid or null; expense_id string format=uuid or null; amount number exclusiveMinimum=0.0 or string |
| DocumentAssociation | client_id | case_id | client_id string format=uuid or null; case_id string format=uuid or null |
| DocumentCreate | title | formatting_mode, jurisdiction, legal_category, document_type, create_case, client_id, case_id, content | formatting_mode general / legal; jurisdiction string or null; legal_category string or null; document_type string or null; create_case boolean; client_id string format=uuid or null; case_id string format=uuid or null; title string minLength=1 maxLength=255; content string |
| DocumentShareCreate | user_id | - | user_id string format=uuid |
| DocumentUpdate | - | title, content, formatting_mode, jurisdiction, legal_category, document_type | title string minLength=1 maxLength=255 or null; content string or null; formatting_mode general / legal or null; jurisdiction string or null; legal_category string or null; document_type string or null |
| EditRequestDecision | decision | - | decision approved / rejected |
| EmployeePreferencesUpdate | - | default_language, automatic_backup_enabled | default_language string minLength=2 maxLength=12 pattern=^[a-z]{2,3}(-[A-Za-z0-9]+)?$ or null; automatic_backup_enabled boolean or null |
| ExpenseCategoryCreate | name | - | name string minLength=1 maxLength=100 |
| ExpenseCreate | client_id, category, amount, expense_date | apply_available_credit, case_id, description, due_date, is_billable | apply_available_credit boolean; client_id string format=uuid; case_id string format=uuid or null; category string minLength=1 maxLength=100; description string maxLength=5000; amount number exclusiveMinimum=0.0 or string; expense_date string format=date; due_date string format=date or null; is_billable boolean |
| FeeAdjustmentCreate | fee_agreement_id, request_key, amount, reason | percentage | fee_agreement_id string format=uuid; request_key string minLength=1 maxLength=100; amount number or string; percentage boolean; reason string minLength=3 maxLength=2000 |
| FeeCreate | title, agreed_amount, payment_schedule, client_id | first_due_date, installment_amount, custom_installments, notes, apply_available_credit, case_id | title string minLength=1 maxLength=255; agreed_amount number minimum=0.0 or string; payment_schedule once / flexible / monthly / custom / hearing_fixed / hearing_additional / completion; first_due_date string format=date or null; installment_amount number exclusiveMinimum=0.0 or string or null; custom_installments array[CustomInstallment] maxItems=600; notes string maxLength=5000 or null; apply_available_credit boolean; client_id string format=uuid; case_id string format=uuid or null |
| CustomInstallment | amount, due_date | - | amount number exclusiveMinimum=0.0 or string; due_date string format=date |
| HearingCreate | hearing_date | notes | hearing_date string format=date; notes string maxLength=5000 or null |
| HearingUpdate | status | hearing_date, billable | status scheduled / completed / postponed / cancelled; hearing_date string format=date or null; billable boolean |
| InitialPaymentDetails | - | fee, advance | fee InitialFee or null; advance InitialAdvance or null |
| InitialAdvance | amount, payment_method, payment_date, idempotency_key | transaction_reference, notes | amount number exclusiveMinimum=0.0 or string; payment_method cash / upi / bank / cheque / card / other; payment_date string format=date; transaction_reference string maxLength=255 or null; idempotency_key string minLength=1 maxLength=100; notes string maxLength=5000 or null |
| InitialFee | title, agreed_amount, payment_schedule | first_due_date, installment_amount, custom_installments, notes | title string minLength=1 maxLength=255; agreed_amount number minimum=0.0 or string; payment_schedule once / flexible / monthly / custom / hearing_fixed / hearing_additional / completion; first_due_date string format=date or null; installment_amount number exclusiveMinimum=0.0 or string or null; custom_installments array[CustomInstallment] maxItems=600; notes string maxLength=5000 or null |
| ManualReminderRequest | kind, obligation_id, recipient | - | kind installment / expense; obligation_id string format=uuid; recipient string format=email |
| PaymentCreate | amount, payment_method, payment_date, idempotency_key, client_id | transaction_reference, notes, auto_allocate_case_id, allocations | amount number exclusiveMinimum=0.0 or string; payment_method cash / upi / bank / cheque / card / other; payment_date string format=date; transaction_reference string maxLength=255 or null; idempotency_key string minLength=1 maxLength=100; notes string maxLength=5000 or null; client_id string format=uuid; auto_allocate_case_id string format=uuid or null; allocations array[AllocationCreate] maxItems=100 |
| PreferencesUpdate | - | transcription_language, default_language, automatic_backup_enabled, jurisdiction_country | transcription_language string minLength=2 maxLength=12 pattern=^[a-z]{2,3}(-[A-Za-z0-9]+)?$ or null; default_language string minLength=2 maxLength=12 pattern=^[a-z]{2,3}(-[A-Za-z0-9]+)?$ or null; automatic_backup_enabled boolean or null; jurisdiction_country string minLength=2 maxLength=2 pattern=^[A-Z]{2}$ or null |
| ReceiptSendRequest | recipient, request_key | confirm_resend | recipient string format=email; request_key string format=uuid; confirm_resend boolean |
| ReminderSettingsRequest | - | dashboard_enabled, email_enabled, whatsapp_enabled, day_offsets, send_time | dashboard_enabled boolean; email_enabled boolean; whatsapp_enabled boolean; day_offsets array[integer] minItems=1 maxItems=30; send_time string pattern=^(?:[01][0-9]&#124;2[0-3]):[0-5][0-9]$ |
| ReversePayment | reason | - | reason string minLength=3 maxLength=2000 |
| SupportingDocumentCreateRequest | template_id, version_id, title | values, mode | template_id string format=uuid; version_id string format=uuid; values object of string or boolean or integer or number or array[string] or array[object of string or boolean or integer or number or null] or null maxProperties=200; title string minLength=1 maxLength=255; mode draft / finalize |
| SupportingDocumentPreviewRequest | template_id, version_id | values | template_id string format=uuid; version_id string format=uuid; values object of string or boolean or integer or number or array[string] or array[object of string or boolean or integer or number or null] or null maxProperties=200 |
| TemplateCreate | name, template_kind, legal_category, case_type, document_type, version | jurisdiction | name string minLength=1 maxLength=255; template_kind primary / supporting; jurisdiction string const=IN; legal_category string minLength=1 maxLength=100 pattern=^[a-z0-9]+(?:-[a-z0-9]+)*$; case_type string minLength=1 maxLength=100 pattern=^[a-z0-9]+(?:-[a-z0-9]+)*$; document_type string minLength=1 maxLength=100 pattern=^[a-z0-9]+(?:-[a-z0-9]+)*$; version TemplateVersionCreate |
| TemplateFormatRequest | original_content_html | formatting_method | original_content_html string minLength=1 maxLength=200000; formatting_method string const=ai |
| TemplatePreviewRequest | version_id | client_id, case_id, values | version_id string format=uuid; client_id string format=uuid or null; case_id string format=uuid or null; values object of string or boolean or integer or number or array[string] or array[object of string or boolean or integer or number or null] or null maxProperties=200 |
| TemplateRefreshRequest | refresh_token | preserve_manual_edits | refresh_token string pattern=^[a-f0-9]{64}$; preserve_manual_edits boolean |
| TemplateReviewRequest | approved | notes | approved boolean; notes string maxLength=10000 |
| TemplateTranslationRequest | source_version_id, language_code | - | source_version_id string format=uuid; language_code string minLength=2 maxLength=35 |
| TemplateUpdate | name | - | name string minLength=1 maxLength=255 |
| TemplateVersionCreate | content_html, field_schema | language_code | language_code string minLength=2 maxLength=35; content_html string minLength=1 maxLength=200000; field_schema TemplateFieldSchema |
| TemplateFieldSchema | fields | schema_version | schema_version 1 / 2; fields array[TemplateField] maxItems=200 |
| TemplateField | key, label, field_type | required, sensitive, help_text, options, required_when, min_items, max_items, item_fields, date_format | key string minLength=1 maxLength=150; label string minLength=1 maxLength=200; field_type text / textarea / date / integer / decimal / select / boolean / address / multiselect / repeater; required boolean; sensitive boolean; help_text string maxLength=500 or null; options array[TemplateFieldOption] maxItems=100; required_when array[TemplateFieldCondition] maxItems=10; min_items integer minimum=0.0 maximum=20.0; max_items integer minimum=1.0 maximum=20.0; item_fields array[TemplateRepeaterItemField] maxItems=20; date_format string const=DD-MM-YYYY or null |
| TemplateFieldCondition | field, operator | value | field string minLength=1 maxLength=150; operator equals / not_equals / is_empty / is_not_empty; value string or boolean or integer or number or null |
| TemplateFieldOption | value, label | - | value string minLength=1 maxLength=100; label string minLength=1 maxLength=200 |
| TemplateRepeaterItemField | key, label, field_type | required, help_text, options, date_format | key string minLength=1 maxLength=40 pattern=^[a-z][a-z0-9_]{0,39}$; label string minLength=1 maxLength=200; field_type text / textarea / date / integer / decimal / boolean / address / select; required boolean; help_text string maxLength=500 or null; options array[TemplateFieldOption] maxItems=50; date_format string const=DD-MM-YYYY or null |
| TemplateWorkspaceSave | original_content_html | version_id, language_code, formatted_content_html, active_content_variant, field_schema, confirm_no_fields | version_id string format=uuid or null; language_code string minLength=2 maxLength=35; original_content_html string minLength=1 maxLength=200000; formatted_content_html string minLength=1 maxLength=200000 or null; active_content_variant original / formatted; field_schema TemplateFieldSchema or null; confirm_no_fields boolean |
| Transfer | target_user_id | - | target_user_id string format=uuid |
| WhatsAppReminderRequest | kind, obligation_id, recipient | - | kind installment / expense; obligation_id string format=uuid; recipient string pattern=^\+[1-9][0-9]{7,14}$ |

## Dictionaries and conditional rules

- Document formatting accepts omitted options. Supplied drafting_mode is Boolean, document_mode selects format or draft, and legal_draft_details allows up to 30 named strings of up to 2,000 characters. Version routes inspect content_html and sanitize editor markup in the route and service. Check malformed metadata and provider boundaries during integration.
- Case completion validates values against the selected field schema, including repeater rows and conditional required fields. Draft saves permit incomplete optional work. Finalization checks missing required keys. The dynamic key stays part of the location.
- Initial fees and advances inherit the parent client and case. Validate case, schedule, first due date, installment amount and aggregate custom amount together. The service checks target ownership and credit within the existing transaction.
- The request contract covers the DocsBee backend. Login, sign-up, email verification, user roles and other identity operations also depend on the external identity API. Their UI controls appear in the frontend matrix.

## Targeted HTTP evidence

The method and path identify the module. Resources below are relative to /api. All requests used the loopback test fixture. Each row represents a single assertion or a synchronized group. Multiple expected codes describe permitted outcomes for the fixture. For synchronized calls the comparison uses the multiset of responses. The first run used an unsupported POST on the assignment collection and returned 405. The corresponding PUT with the target user appears separately. Seed corrections included assigning a managed draft query, correcting transaction endpoints and configuring the directory fixture. The email and upload fixes have separate post-fix rows. Test identities, private data and response bodies are omitted.

| Method and resource | Actor | Rule or action | Expected HTTP | Actual HTTP | Status |
| --- | --- | --- | --- | --- | --- |
| GET /clients/:id | admin | read client | 200 | 200 | Passed |
| POST /clients/ | admin | duplicate phone | 409 | 409 | Passed |
| PATCH /clients/:id | admin | optional patch | 200 | 200 | Passed |
| GET /clients/:id | employee | client hidden employee | 403, 404 | 404 | Passed |
| GET /clients/:id | other | client hidden other | 403, 404 | 404 | Passed |
| GET /clients/:id | limited | client hidden limited | 403, 404 | 403 | Passed |
| POST /clients/:id/assignments | admin | assignment | 200, 201 | 201 | Passed |
| GET /clients/:id | employee | employee can see assigned | 200 | 200 | Passed |
| POST /clients/:id/assignments | admin | tenant assignment | 403, 404, 422 | 404 | Passed |
| POST /clients/:id/assignments | admin | duplicate assignment | 200, 201, 409 | 409 | Passed |
| POST /clients/:id/cases | admin | case | 200, 201 | 201 | Passed |
| PATCH /cases/:id | admin | case edit | 200 | 200 | Passed |
| PATCH /cases/:id | admin | case date conflict | 422 | 422 | Passed |
| PATCH /cases/:id/outcome | admin | outcome missing | 422 | 422 | Passed |
| PATCH /cases/:id/outcome | admin | outcome correct | 200 | 200 | Passed |
| PATCH /cases/:id/outcome | admin | outcome reset | 200 | 200 | Passed |
| POST /cases/:id/archive | admin | case archive | 200, 201 | 200 | Passed |
| POST /cases/:id/restore | admin | case restore | 200, 201 | 200 | Passed |
| GET /cases/:id | employee | assigned case employee | 200 | 200 | Passed |
| PATCH /cases/:id | employee | deny case edit employee | 403, 404 | 403 | Passed |
| GET /cases/:id | other | assigned case other | 403, 404 | 404 | Passed |
| PATCH /cases/:id | other | deny case edit other | 403, 404 | 404 | Passed |
| GET /cases/:id | limited | assigned case limited | 403, 404 | 403 | Passed |
| PATCH /cases/:id | limited | deny case edit limited | 403, 404 | 403 | Passed |
| POST /cases/:id/blank-documents | admin | supporting blank title | 422 | 422 | Passed |
| POST /cases/:id/blank-documents | admin | new supporting | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | case with draft | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | case with lawyer | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | unrelated lawyer | 404, 422 | 404 | Passed |
| POST /clients/:id/cases | admin | conflicting options | 422 | 422 | Passed |
| POST /documents/ | admin | create document | 200, 201 | 201 | Passed |
| PUT /documents/:id | admin | save text | 200 | 200 | Passed |
| PUT /documents/:id | admin | blank title | 422 | 422 | Passed |
| GET /documents/:id | admin | retained | 200 | 200 | Passed |
| GET /documents/:id | other | document hidden other | 403, 404 | 404 | Passed |
| PUT /documents/:id | other | document write other | 403, 404 | 404 | Passed |
| GET /documents/:id | employee | document hidden employee | 403, 404 | 404 | Passed |
| PUT /documents/:id | employee | document write employee | 403, 404 | 404 | Passed |
| GET /documents/:id | limited | document hidden limited | 403, 404 | 404 | Passed |
| PUT /documents/:id | limited | document write limited | 403, 404 | 404 | Passed |
| POST /documents/:id/shares | admin | cross-account share | 403, 404, 422 | 404 | Passed |
| POST /documents/:id/shares | admin | share | 200, 201 | 201 | Passed |
| GET /documents/:id | employee | read shared | 200 | 200 | Passed |
| PUT /documents/:id | employee | deny shared edit | 403, 404 | 403 | Passed |
| DELETE /documents/:id/shares/:id | admin | revoke share | 200, 204 | 200 | Passed |
| POST /documents/:id/versions | admin | empty version | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | valid version | 200, 201 | 200 | Passed |
| DELETE /documents/:id | admin | trash document | 200, 204 | 200 | Passed |
| POST /documents/:id/restore | admin | restore document | 200, 201 | 200 | Passed |
| POST /payments/fees | admin | create fee | 200, 201 | 201 | Passed |
| POST /payments/expenses | admin | create expense | 200, 201 | 201 | Passed |
| POST /payments/transactions | admin | valid payment | 200, 201 | 201 | Passed |
| POST /clients/:id/archive | admin | client archive | 200, 201 | 200 | Passed |
| POST /clients/:id/restore | admin | client restore | 200, 201 | 200 | Passed |
| DELETE /clients/:id/assignments/:id | admin | revoke client before case | 204, 404 | 404 | Passed |
| POST /clients/:id/assignments | admin | explicit client link | 201 | 201 | Passed |
| PUT /cases/:id/assignments/:id | admin | create case assignment | 204 | 204 | Passed |
| GET /cases/:id | employee | assigned employee | 200 | 200 | Passed |
| DELETE /cases/:id/assignments/:id | admin | remove assignment | 204 | 204 | Passed |
| DELETE /clients/:id/assignments/:id | admin | remove client | 204 | 204 | Passed |
| GET /clients/:id | employee | after revocation | 404 | 404 | Passed |
| PATCH /clients/:id | employee | deny edit client | 403 | 403 | Passed |
| PATCH /clients/:id | limited | deny edit client | 403 | 403 | Passed |
| PATCH /clients/:id | other | deny edit client | 404 | 404 | Passed |
| POST /clients/:id/assignments | admin | employee authorized transfer fixture | 201, 200 | 201 | Passed |
| POST /employees/:id/reassign | admin | employee transfer 12 | 422 | 422 | Passed |
| POST /employees/:id/reassign | admin | employee transfer 14 | 404 | 404 | Passed |
| POST /employees/:id/reassign | admin | employee transfer 13 | 422 | 422 | Passed |
| POST /employees/:id/reassign | admin | employee transfer 11 | 200 | 200 | Passed |
| GET /clients/:id | employee | employee after transfer | 404 | 404 | Passed |
| GET /employees/:id/deletion-readiness | limited | permissions role | 403 | 403 | Passed |
| POST /employees/:id/prepare-deletion | admin | disabled employee authorization | 403 | 403 | Passed |
| GET /payments/summary | limited | summary scoped | 403 | 403 | Passed |
| GET /employees/activity | admin | audit history | 200 | 200 | Passed |
| PUT /preferences/ | admin | null preference | 200 | 200 | Passed |
| POST /clients/ | admin | malformed JSON | 422 | 422 | Passed |
| PATCH /clients/:id | admin | unknown nested update | 422 | 422 | Passed |
| PATCH /clients/:id | admin | wrong string type | 422 | 422 | Passed |
| POST /payments/fees | admin | unknown backend schedule | 422 | 422 | Passed |
| POST /payments/fees | admin | create concurrency target | 200, 201 | 201 | Passed |
| POST /payments/transactions | admin | same key | 201, 409, 409, 409, 409 | 201, 409, 409, 409, 409 | Passed |
| POST /payments/transactions | admin | same balance | 201, 422 | 201, 422 | Passed |
| GET /clients/:id/payments | admin | re-read charges | 200 | 200 | Passed |
| POST /clients/ | admin | duplicate client race | 201, 409, 409, 409 | 409, 409, 409, 201 | Passed |
| POST /clients/:id/cases | admin | distinct case race | 201, 201, 201 | 201, 201, 201 | Passed |
| PATCH /clients/:id | admin | common client edits | 200, 200 | 200, 200 | Passed |
| PATCH /clients/:id | admin | partial name updates | 200, 200 | 200, 200 | Passed |
| POST /documents/ | admin | version fixture | 200, 201 | 201 | Passed |
| POST /documents/:id/versions | admin | create version | 200, 201 | 200 | Passed |
| PUT /documents/:id/versions/:id | admin | version concurrent saves | 200, 200 | 200, 200 | Passed |
| POST /payments/transactions | admin | uncertain replay | 409 | 409 | Passed |
| POST /payments/transactions | expired | expired write | 401 | 401 | Passed |
| POST /payments/transactions | admin | post expiry retry | 200, 201 | 201 | Passed |
| POST /payments/transactions | limited | restricted scope | 403 | 403 | Passed |
| POST /payments/transactions | employee | staff money write | 403 | 403 | Passed |
| POST /payments/transactions | other | other office denial | 404 | 404 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid last_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid last_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| GET /preferences/ | admin | initial prefs admin | 200 | 200 | Passed |
| GET /preferences/ | employee | initial prefs employee | 200 | 200 | Passed |
| GET /preferences/ | limited | initial prefs limited | 200 | 200 | Passed |
| GET /preferences/ | other | initial prefs other | 200 | 200 | Passed |
| PUT /preferences/ | admin | new values | 200 | 200 | Passed |
| POST /clients/ | admin | conflict fixture | 409 | 409 | Passed |
| POST /clients/:id/assignments | admin | assignment | 201 | 201 | Passed |
| POST /clients/:id/assignments | admin | duplicate assignment | 409 | 409 | Passed |
| GET /clients/:id | employee | after assignment | 200 | 200 | Passed |
| PATCH /clients/:id | admin | patch contact | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch contact | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch contact | 422 | 422 | Passed |
| GET /employees/:id/workload | limited | transfer guard | 403 | 403 | Passed |
| POST /templates | admin | legal unsupported model | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | designated case lawyer | 200, 201 | 201 | Passed |
| GET /cases/:id | employee | case permission | 200 | 200 | Passed |
| GET /cases/:id | limited | denied lawyer access | 403 | 403 | Passed |
| GET /cases/:id | other | denied cross account lawyer | 404 | 404 | Passed |
| POST /clients/:id/cases | admin | case bad amount | 422 | 422 | Passed |
| PATCH /clients/:id | expired | rejected expiry | 401 | 401 | Passed |
| PATCH /clients/:id | expired | rejected expiry | 401 | 401 | Passed |
| PATCH /clients/:id | expired | rejected expiry | 401 | 401 | Passed |
| PATCH /clients/:id | expired | rejected expiry | 401 | 401 | Passed |
| PATCH /clients/:id | expired | rejected expiry | 401 | 401 | Passed |
| GET /employees/:id/workload | admin | employee workload | 200 | 200 | Passed |
| GET /employees/:id/preferences | admin | read settings | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | empty settings | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | valid settings | 200 | 200 | Passed |
| GET /employees/:id/deletion-readiness | other | readiness other | 404 | 404 | Passed |
| GET /employees/:id/deletion-readiness | limited | readiness limited | 403 | 403 | Passed |
| GET /employees/:id/deletion-readiness | admin | readiness admin | 200 | 200 | Passed |
| GET /employees/:id/workload | admin | employee workload | 200 | 200 | Passed |
| GET /employees/:id/preferences | admin | read settings | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | empty settings | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | employee invalid setting | 422 | 422 | Passed |
| PATCH /employees/:id/preferences | admin | valid settings | 200 | 200 | Passed |
| GET /employees/:id/deletion-readiness | other | readiness other | 404 | 404 | Passed |
| GET /employees/:id/deletion-readiness | limited | readiness limited | 403 | 403 | Passed |
| GET /employees/:id/deletion-readiness | admin | readiness admin | 200 | 200 | Passed |
| GET /employees/:id/workload | admin | employee workload | 404 | 404 | Passed |
| GET /employees/:id/preferences | admin | read settings | 404 | 404 | Passed |
| PATCH /employees/:id/preferences | admin | empty settings | 404 | 404 | Passed |
| POST /clients/:id/assignments | admin | client assignment | 200, 409, 201 | 409 | Passed |
| PUT /cases/:id/assignments/:id | admin | assign to case | 204 | 204 | Passed |
| GET /cases/:id | employee | employee access | 200 | 200 | Passed |
| POST /employees/:id/reassign | admin | employee handoff 12 | 422 | 422 | Passed |
| POST /employees/:id/reassign | admin | employee handoff 14 | 404 | 404 | Passed |
| POST /employees/:id/reassign | admin | employee handoff 13 | 422 | 422 | Passed |
| POST /employees/:id/reassign | admin | employee handoff 11 | 200 | 200 | Passed |
| GET /clients/:id | employee | scope after reassignment | 404 | 404 | Passed |
| PATCH /clients/:id | admin | empty client | 200 | 200 | Passed |
| PATCH /cases/:id | admin | empty case | 200 | 200 | Passed |
| PUT /preferences/ | admin | empty preferences | 200 | 200 | Passed |
| PUT /payments/settings | admin | empty reminders | 200 | 200 | Passed |
| POST /documents/ | admin | blank body target | 200, 201 | 201 | Passed |
| PUT /documents/:id | admin | empty document | 200 | 200 | Passed |
| POST /documents/:id/versions | admin | empty version | 422 | 422 | Passed |
| POST /documents/:id/format | admin | no options provider stub | 422, 502, 503 | 503 | Mocked |
| POST /documents/:id/format | admin | unknown format | 422 | 422 | Passed |
| POST /documents/:id/export/docx | admin | bad docx | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | create version | 200, 201 | 200 | Passed |
| PUT /documents/:id/versions/:id | admin | blank version modification | 422 | 422 | Passed |
| GET /documents/:id | admin | retained | 200 | 200 | Passed |
| POST /documents/:id/versions | admin | invalid version value | 422 | 422 | Passed |
| POST /internal/jobs/qa-local-fixture | admin | local cancellation | 503 | 503 | Mocked |
| POST /clients/ | admin | create new client | 200, 201 | 201 | Passed |
| POST /clients/ | admin | phone duplicate | 409 | 409 | Passed |
| POST /clients/ | admin | visibility isolated | 200, 201 | 201 | Passed |
| GET /clients/:id | employee | hidden before | 404 | 404 | Passed |
| POST /clients/:id/assignments | admin | assign employee | 200, 201 | 201 | Passed |
| GET /clients/:id | employee | visible initially | 200 | 200 | Passed |
| DELETE /clients/:id/assignments/:id | admin | delete assignment | 200, 204 | 204 | Passed |
| GET /clients/:id | employee | after removal | 404 | 404 | Passed |
| DELETE /cases/:id/assignments/:id | admin | remove remaining lawyer | 204 | 204 | Passed |
| GET /clients/:id | employee | after final scope removal | 404 | 404 | Passed |
| GET /clients/:id/cases | employee | old selection read restricted | 404, 403 | 404 | Passed |
| POST /payments/fees | admin | valid monthly | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | invalid association monthly | 404 | 404 | Passed |
| POST /payments/fees | admin | valid custom | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | invalid association custom | 404 | 404 | Passed |
| POST /payments/fees | admin | valid once | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | invalid association once | 404 | 404 | Passed |
| POST /payments/fees | admin | valid hearing_fixed | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | invalid association hearing_fixed | 404 | 404 | Passed |
| PUT /payments/settings | admin | settings validation | 200 | 200 | Passed |
| PUT /payments/settings | admin | settings validation | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings validation | 422 | 422 | Passed |
| POST /cases/:id/assignments | admin | deny cross association | 405 | 405 | Passed |
| GET /payments/settings | admin | capture settings | 200 | 200 | Passed |
| GET /templates/:id/versions | admin | template edit allowed | 200 | 200 | Passed |
| GET /templates/:id | admin | template preview metadata | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | null & partial settings | 422 | 422 | Passed |
| GET /documents/ | admin | sample document | 200 | 200 | Passed |
| GET /employees/:id/preferences | admin | employees portal | 200 | 200 | Passed |
| GET /employees/:id/workload | limited | restricted transfers | 403 | 403 | Passed |
| POST /employees/:id/reassign | admin | employee own lawyer role | 422 | 422 | Passed |
| POST /documents/ | admin | empty PUT seed | 200, 201 | 201 | Passed |
| PUT /documents/:id | admin | empty PUT | 200 | 200 | Passed |
| PATCH /clients/:id | admin | empty client | 200 | 200 | Passed |
| PATCH /cases/:id | admin | empty case | 200 | 200 | Passed |
| PUT /documents/:id | admin | empty document | 200 | 200 | Passed |
| PUT /preferences/ | admin | empty preferences | 200 | 200 | Passed |
| PUT /payments/settings | admin | empty reminders | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | empty staff | 200 | 200 | Passed |
| GET /templates | admin | negative page | 422 | 422 | Passed |
| GET /documents/ | admin | negative page | 422 | 422 | Passed |
| GET /cases | admin | negative page | 422 | 422 | Passed |
| GET /payments/transactions | admin | negative page | 422 | 422 | Passed |
| GET /clients/ | admin | negative page | 422 | 422 | Passed |
| POST /clients/ | admin | invalid domain | 422 | 422 | Passed |
| POST /clients/ | admin | invalid domain | 422 | 422 | Passed |
| POST /clients/ | admin | invalid domain | 422 | 422 | Passed |
| POST /clients/ | admin | invalid domain | 422 | 422 | Passed |
| POST /payments/transactions | admin | record credit | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | once fee | 200, 201 | 201 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | allocate 0 | 422 | 422 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | allocate 30.01 | 422 | 422 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | allocate 29.99 | 200 | 200 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | allocate 29.99 | 409 | 409 | Passed |
| POST /payments/transactions/:id/receipt | admin | receipt | 200, 201 | 200 | Passed |
| POST /templates | admin | template fixture | 200, 201 | 201 | Passed |
| GET /templates/:id/versions/:id | admin | read managed draft | 200 | 200 | Passed |
| PUT /templates/:id/versions/:id | admin | update valid version | 200 | 200 | Passed |
| POST /templates/:id/versions/:id/submit | admin | submit | 200, 201 | 200 | Passed |
| POST /templates/:id/versions/:id/review | employee | review rejection | 200 | 200 | Passed |
| POST /templates/:id/versions/:id/publish | admin | approval requires resubmission | 409 | 409 | Passed |
| POST /templates/:id/versions/:id/submit | admin | submit rejected draft | 200, 201 | 200 | Passed |
| POST /templates/:id/versions/:id/review | employee | approve | 200 | 200 | Passed |
| POST /templates/:id/versions/:id/publish | admin | publish | 200, 201 | 200 | Passed |
| POST /clients/:id/cases | admin | dynamic case draft | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | dynamic case finalize | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | dynamic case finalize | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | dynamic case draft | 422 | 422 | Passed |
| GET /employees/:id/preferences | admin | staff preferences | 404, 200 | 200 | Passed |
| POST /documents/ | admin | editor target | 200, 201 | 201 | Passed |
| GET /clients/:id | admin | original | 200 | 200 | Passed |
| PATCH /clients/:id | admin | empty update | 200 | 200 | Passed |
| GET /clients/:id | admin | empty retained | 200 | 200 | Passed |
| GET /cases/:id | admin | original | 200 | 200 | Passed |
| PATCH /cases/:id | admin | empty update | 200 | 200 | Passed |
| GET /cases/:id | admin | empty retained | 200 | 200 | Passed |
| GET /documents/:id | admin | original | 200 | 200 | Passed |
| PUT /documents/:id | admin | empty update | 200 | 200 | Passed |
| GET /documents/:id | admin | empty retained | 200 | 200 | Passed |
| POST /documents/:id/export/docx | admin | blank export | 422 | 422 | Passed |
| POST /documents/:id/format | admin | format unavailable | 503 | 503 | Mocked |
| POST /documents/:id/format | admin | null format | 503 | 503 | Mocked |
| POST /documents/:id/versions | admin | version | 200, 201 | 200 | Passed |
| PUT /documents/:id/versions/:id | admin | version required | 422 | 422 | Passed |
| GET /documents/:id/versions/:id | admin | version retained | 200 | 200 | Passed |
| GET /employees/:id/preferences | admin | prior values | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | admin | defaults | 200 | 200 | Passed |
| GET /employees/:id/preferences | admin | preserved | 200 | 200 | Passed |
| GET /preferences/ | admin | prior values | 200 | 200 | Passed |
| PUT /preferences/ | admin | defaults | 200 | 200 | Passed |
| GET /preferences/ | admin | preserved | 200 | 200 | Passed |
| GET /payments/settings | admin | prior values | 200 | 200 | Passed |
| PUT /payments/settings | admin | defaults | 200 | 200 | Passed |
| GET /payments/settings | admin | preserved | 200 | 200 | Passed |
| POST /clients/ | limited | permission | 403, 404 | 403 | Passed |
| POST /clients/ | expired | session expiry | 401 | 401 | Passed |
| PATCH /cases/:id | limited | permission | 403, 404 | 403 | Passed |
| PATCH /cases/:id | expired | session expiry | 401 | 401 | Passed |
| DELETE /documents/:id | limited | permission | 403, 404 | 403 | Passed |
| DELETE /documents/:id | expired | session expiry | 401 | 401 | Passed |
| PUT /documents/:id/versions/:id | other | denied overwrite | 403, 404 | 404 | Passed |
| POST /transcriptions/ | admin | false header | 415 | 415 | Passed |
| POST /transcriptions/ | admin | empty language | 422 | 422 | Passed |
| POST /recordings/upload | admin | false header | 415 | 415 | Passed |
| POST /recordings/upload | admin | empty language | 422 | 422 | Passed |
| POST /transcriptions/ | admin | provider | 400 | 400 | Mocked |
| POST /clients/:id/files | admin | false mime | 415 | 415 | Passed |
| GET /preferences/ | admin | read | 200 | 200 | Passed |
| PUT /preferences/ | admin | empty update | 200 | 200 | Passed |
| GET /payments/settings | admin | read | 200 | 200 | Passed |
| PUT /payments/settings | admin | empty update | 200 | 200 | Passed |
| POST /documents/ | admin | document fixture | 200, 201 | 201 | Passed |
| POST /documents/:id/versions | admin | earlier version | 200, 201 | 200 | Passed |
| POST /documents/:id/versions | admin | latest version | 200, 201 | 200 | Passed |
| POST /payments/fees | admin | fee | 200, 201 | 201 | Passed |
| GET /payments/targets | admin | payment targets | 200 | 200 | Passed |
| GET /payments/adjustments | admin | adjustment history | 200 | 200 | Passed |
| GET /templates/default | admin | default system absent | 404 | 404 | Passed |
| POST /payments/expense-categories | admin | new expense category | 200, 201 | 201 | Passed |
| POST /payments/expense-categories | admin | repeat expense category | 200, 201, 409 | 201 | Passed |
| GET /clients/:id/reminder-consent | admin | consent | 200 | 200 | Passed |
| GET /documents/:id/association | admin | association | 200 | 200 | Passed |
| POST /documents/:id/edit-requests | admin | share request guard | 403 | 403 | Passed |
| POST /documents/:id/legal-draft-preflight | admin | draft preflight | 422 | 422 | Passed |
| POST /cases/:id/payments/confirm-completion | admin | completion condition | 409 | 409 | Passed |
| POST /payments/notifications/refresh | admin | update local notices | 200, 201 | 200 | Passed |
| PATCH /payments/notifications/read-all | admin | read notices | 200 | 200 | Passed |
| PATCH /documents/:id/active-version/:id | admin | active version | 200 | 200 | Passed |
| DELETE /documents/:id/versions/:id | admin | retire version | 200 | 200 | Passed |
| POST /documents/:id/versions/:id/restore | admin | restore version | 200, 201 | 200 | Passed |
| DELETE /documents/:id/versions/:id | admin | retire again | 200 | 200 | Passed |
| DELETE /documents/:id/versions/:id/permanent | admin | purge own test version | 200 | 200 | Passed |
| GET /documents/:id/versions/:id | admin | missing version | 404, 410 | 404 | Passed |
| POST /templates/:id/versions/:id/revision | admin | published revision | 409 | 409 | Passed |
| GET /documents/:id/versions/:id | admin | integrity read | 200 | 200 | Passed |
| DELETE /templates/:id | admin | template archive | 204 | 204 | Passed |
| POST /templates/:id/restore | admin | restore custom template | 204 | 204 | Passed |
| GET /templates/:id/versions/:id | admin | integrity read restored | 200 | 200 | Passed |
| GET /preferences/ | admin | personal choices | 200 | 200 | Passed |
| DELETE /templates/:id | admin | delete own template | 204 | 204 | Passed |
| POST /templates/:id/restore | admin | restore own template | 204 | 204 | Passed |
| GET /templates/:id | admin | restored template read | 200 | 200 | Passed |
| GET /preferences/ | admin | preferences read after first use | 200 | 200 | Passed |
| GET /preferences/ | employee | preferences read after first use | 200 | 200 | Passed |
| GET /preferences/ | limited | preferences read after first use | 200 | 200 | Passed |
| GET /preferences/ | other | preferences read after first use | 200 | 200 | Passed |
| PUT /payments/settings | admin | settings probe | 200 | 200 | Passed |
| PUT /payments/settings | admin | empty partial | 200 | 200 | Passed |
| GET /payments/settings | admin | read settings | 200 | 200 | Passed |
| PUT /payments/settings | admin | restore offsets | 200 | 200 | Passed |
| GET /payments/settings | admin | payment options | 200 | 200 | Passed |
| PUT /payments/settings | admin | change offsets | 200 | 200 | Passed |
| PUT /payments/settings | admin | replace with defaults | 200 | 200 | Passed |
| GET /payments/settings | admin | defaults persisted | 200 | 200 | Passed |
| PUT /payments/settings | admin | restore prior | 200 | 200 | Passed |
| GET /preferences/ | admin | settings before | 200 | 200 | Passed |
| PUT /preferences/ | admin | changed preference | 200 | 200 | Passed |
| PUT /preferences/ | admin | settings omitted | 200 | 200 | Passed |
| PUT /preferences/ | admin | restore own | 200 | 200 | Passed |
| GET /cases/:id | admin | case record | 200 | 200 | Passed |
| GET /templates/:id/versions/:id | admin | draft or public | 200 | 200 | Passed |
| POST /clients/:id/cases/template-preview | admin | schema date | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | schema date | 422 | 422 | Passed |
| POST /documents/ | admin | empty export check | 200, 201 | 201 | Passed |
| POST /documents/:id/export/docx | admin | html required | 422 | 422 | Passed |
| POST /documents/:id/export/docx | admin | valid empty markup | 200, 422 | 422 | Passed |
| POST /documents/:id/export/docx | admin | valid html | 200 | 200 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid first_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid last_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid last_name | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid phone_number | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| POST /clients/ | admin | client invalid email | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch first_name | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch last_name | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch email | 200 | 200 | Passed |
| PATCH /clients/:id | admin | patch phone_number | 422 | 422 | Passed |
| PATCH /clients/:id | admin | patch email | 200 | 200 | Passed |
| POST /clients/ | admin | client optional | 200, 201 | 201 | Passed |
| POST /clients/ | admin | client normalized duplicate | 409 | 409 | Passed |
| POST /clients/ | admin | client extra | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case case_title | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case case_title | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case case_type | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case case_type | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case status | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case court_name | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case case_title | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case initial_lawyer_ids | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case filing_date | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | case initial_lawyer_ids | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | order | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | missing dynamic ids | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | empty manual draft | 422 | 422 | Passed |
| POST /documents/ | admin | document title | 422 | 422 | Passed |
| POST /documents/ | admin | document title | 422 | 422 | Passed |
| POST /documents/ | admin | document title | 422 | 422 | Passed |
| POST /documents/ | admin | document title | 422 | 422 | Passed |
| POST /documents/ | admin | document title | 422 | 422 | Passed |
| POST /documents/ | admin | min title empty body | 200, 201 | 201 | Passed |
| POST /documents/ | admin | max title | 200, 201 | 201 | Passed |
| POST /documents/ | admin | wrong relationship | 422 | 422 | Passed |
| POST /documents/ | other | inaccessible linkage | 403, 404 | 404 | Passed |
| POST /documents/ | admin | link client and case | 200, 201 | 201 | Passed |
| GET /clients/:id/documents | admin | list client documents | 200 | 200 | Passed |
| GET /cases/:id/documents | admin | list case documents | 200 | 200 | Passed |
| PATCH /cases/:id/outcome | admin | outcome conditions | 422 | 422 | Passed |
| PATCH /cases/:id/outcome | admin | outcome conditions | 422 | 422 | Passed |
| PATCH /cases/:id/outcome | admin | outcome conditions | 422 | 422 | Passed |
| PUT /preferences/ | admin | preference invalid | 422 | 422 | Passed |
| PUT /preferences/ | admin | preference invalid | 422 | 422 | Passed |
| PUT /preferences/ | admin | preference invalid | 422 | 422 | Passed |
| PUT /preferences/ | admin | save preference | 200 | 200 | Passed |
| PATCH /employees/:id/preferences | limited | employee preferences denied | 403 | 403 | Passed |
| POST /employees/:id/reassign | admin | transfer invalid | 403, 404, 422 | 422 | Passed |
| POST /employees/:id/reassign | admin | transfer invalid | 403, 404, 422 | 404 | Passed |
| POST /employees/:id/reassign | admin | transfer invalid | 403, 404, 422 | 404 | Passed |
| PUT /payments/settings | admin | settings day_offsets | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings day_offsets | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings day_offsets | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings day_offsets | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings day_offsets | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings send_time | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings send_time | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings send_time | 422 | 422 | Passed |
| PUT /payments/settings | admin | settings boundaries | 200 | 200 | Passed |
| POST /payments/transactions | admin | invalid payment 0 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 1 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 2 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 3 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 4 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 5 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 6 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 7 | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid payment 8 | 422 | 422 | Passed |
| POST /payments/transactions | admin | future payment | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid double target | 422 | 422 | Passed |
| POST /payments/transactions | admin | invalid nested amount | 422 | 422 | Passed |
| POST /payments/transactions | admin | empty idempotency | 422 | 422 | Passed |
| POST /payments/expenses | admin | future expense | 422 | 422 | Passed |
| POST /payments/expenses | admin | precision expense | 422 | 422 | Passed |
| POST /payments/expenses | limited | restricted expenses | 403 | 403 | Passed |
| POST /payments/fees | admin | incomplete fee once | 422 | 422 | Passed |
| POST /payments/fees | admin | incomplete fee monthly | 422 | 422 | Passed |
| POST /payments/fees | admin | incomplete fee custom | 422 | 422 | Passed |
| POST /payments/fees | admin | incomplete fee hearing_fixed | 422 | 422 | Passed |
| POST /payments/fees | admin | valid monthly | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | too many months | 422 | 422 | Passed |
| POST /payments/fees | admin | custom exact | 200, 201 | 201 | Passed |
| POST /payments/fees | admin | custom wrong sum | 422 | 422 | Passed |
| POST /payments/fees | admin | zero allowed fee | 200, 201 | 201 | Passed |
| GET /clients/ | expired | expired | 401 | 401 | Passed |
| GET /clients/ | anonymous | missing | 401 | 401 | Passed |
| POST /templates | limited | template create denied | 403 | 403 | Passed |
| POST /templates | admin | valid draft | 200, 201 | 201 | Passed |
| PATCH /templates/:id | admin | save title | 200 | 200 | Passed |
| POST /templates/:id/versions/:id/review | admin | review before submission | 403, 409 | 403 | Passed |
| POST /templates/:id/versions/:id/publish | admin | publish before submission | 409 | 409 | Passed |
| POST /templates/:id/versions/:id/submit | admin | submit for review | 200, 201 | 200 | Passed |
| POST /templates/:id/versions/:id/review | admin | reject without reasons | 422 | 422 | Passed |
| POST /templates/:id/versions/:id/review | admin | invalid review type | 422 | 422 | Passed |
| POST /templates/:id/versions/:id/review | admin | self approval | 403, 409 | 403 | Passed |
| POST /templates/:id/versions/:id/review | employee | review by approver | 200 | 200 | Passed |
| POST /templates/:id/versions/:id/publish | admin | publish reviewed | 200, 201 | 200 | Passed |
| GET /templates/:id | other | different organization | 403, 404 | 404 | Passed |
| POST /templates/:id/versions | admin | create second version | 200, 201 | 201 | Passed |
| POST /templates/:id/versions | admin | unsafe placeholder | 422 | 422 | Passed |
| POST /templates/:id/versions | admin | blank content | 422 | 422 | Passed |
| POST /templates/:id/versions | admin | invalid language | 422 | 422 | Passed |
| POST /templates/:id/versions | admin | undeclared | 422 | 422 | Passed |
| GET /templates/:id/versions | admin | list versions | 200 | 200 | Passed |
| POST /templates/:id/preview | admin | missing preview arguments | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | new case with template | 200, 201 | 201 | Passed |
| POST /clients/:id/cases | admin | invalid draft | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | invalid draft | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | invalid draft | 422 | 422 | Passed |
| POST /clients/:id/cases | admin | invalid draft | 422 | 422 | Passed |
| POST /documents/ | admin | document inline | 200, 201 | 201 | Passed |
| DELETE /documents/:id | admin | archive | 200, 204 | 200 | Passed |
| POST /documents/:id/restore | admin | restore | 200, 201 | 200 | Passed |
| POST /documents/:id/versions | admin | format version invalid | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | format version invalid | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | format version invalid | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | format version invalid | 422 | 422 | Passed |
| POST /documents/:id/versions | admin | format version invalid | 422 | 422 | Passed |
| POST /documents/:id/format | admin | format request invalid | 400, 422 | 422 | Passed |
| POST /documents/:id/format | admin | format request invalid | 400, 422 | 422 | Passed |
| POST /documents/:id/format | admin | format request invalid | 400, 422 | 422 | Passed |
| POST /documents/:id/format | admin | format request invalid | 400, 422 | 422 | Passed |
| POST /documents/:id/shares | admin | share allowed | 200, 201 | 201 | Passed |
| POST /documents/:id/shares | admin | duplicate share | 409, 200 | 409 | Passed |
| GET /documents/:id | employee | allowed employee | 200 | 200 | Passed |
| PUT /documents/:id | employee | deny change | 403 | 403 | Passed |
| DELETE /documents/:id/shares/:id | admin | revoke | 200, 204 | 200 | Passed |
| GET /documents/:id | employee | revoked read | 403, 404 | 404 | Passed |
| GET /cases/:id | employee | employee case assigned | 200 | 200 | Passed |
| DELETE /cases/:id/assignments/:id | admin | unassign | 204, 200 | 204 | Passed |
| DELETE /clients/:id/assignments/:id | admin | remove client assignment | 200, 204 | 204 | Passed |
| PATCH /clients/:id | expired | expired client patch | 401 | 401 | Passed |
| PATCH /clients/:id | limited | expired client patch | 403 | 403 | Passed |
| GET /employees/:id/preferences | limited | preference restricted | 403 | 403 | Passed |
| POST /payments/transactions | admin | create credit | 200, 201 | 201 | Passed |
| POST /payments/transactions/:id/receipt | admin | issue receipt | 200, 201 | 200 | Passed |
| GET /payments/receipts/:id | admin | receipt access | 200 | 200 | Passed |
| GET /payments/receipts/:id/download | admin | receipt pdf download | 200 | 200 | Passed |
| GET /payments/receipts/:id/email-history | admin | receipt attempts | 200 | 200 | Passed |
| GET /payments/receipts/:id | other | unauthorized receipt | 404 | 404 | Passed |
| POST /payments/fees | admin | charge | 200, 201 | 201 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | credit amount 0 | 422 | 422 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | credit amount 20.11 | 422 | 422 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | credit amount 20.10 | 200, 201 | 200 | Passed |
| POST /payments/transactions/:id/allocate-credit | admin | credit amount 20.10 | 409 | 409 | Passed |
| POST /employees/:id/reassign | limited | no permission profile | 403 | 403 | Passed |
| GET /clients/ | admin | too many results | 422 | 422 | Passed |
| GET /cases | admin | too many results | 422 | 422 | Passed |
| GET /documents/ | admin | too many results | 422 | 422 | Passed |
| GET /templates | admin | too many results | 422 | 422 | Passed |
| GET /payments/transactions | admin | too many results | 422 | 422 | Passed |
| GET /employees/activity | admin | too many results | 422 | 422 | Passed |
| GET /recordings | admin | too many results | 422 | 422 | Passed |
| PUT /preferences/ | admin | self preferences | 422 | 422 | Passed |
| POST /templates | admin | undeclared placeholder | 422 | 422 | Passed |
| POST /templates | admin | bad placeholder syntax | 422 | 422 | Passed |
| POST /templates | admin | invalid legal case type | 422 | 422 | Passed |
| POST /templates | admin | no-field draft | 200, 201 | 201 | Passed |
| GET /payments/settings | admin | read reminders | 200 | 200 | Passed |
| GET /payments/reminders/history | admin | unconfigured reminder history | 200 | 200 | Passed |
| GET /payments/collections | admin | single month totals | 200 | 200 | Passed |
| GET /employees/:id/deletion-readiness | admin | inactive employees | 200, 404, 409 | 404 | Passed |
