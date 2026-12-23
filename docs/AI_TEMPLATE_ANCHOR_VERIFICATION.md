# AI template field identification verification

## Current source references

The earlier request asked Gemini to reproduce an exact substring and disambiguate repeated text inside a decoded HTML node. Equivalent-looking Unicode, decoded entities, spaces, and inline tags could make a proposed anchor unresolvable. The current request retains structural tags and carries the original decoded text once, interleaved with numbered references at available boundaries. The request and response carry the same SHA-256 identifier of the exact original HTML. A reference resolves only against that analyzed snapshot.

Gemini chooses every semantic field, its party or purpose, its metadata, and its references. The reference map encodes source positions, including endpoints on labels with no blank marker. It skips positions inside words, HTML entities, contiguous blanks, and Unicode joiner sequences. A reference at the end of an explicit underscore blank replaces that run. If the run spans inline elements, the placeholder takes the first underscore's formatting and each element remains intact. Markerless fields still use insertion. The compiler preserves surrounding text and whitespace, including underscore runs at unselected locations.

Gemini groups each field's locations under the field definition. The backend rejects stale source IDs, unknown or reused references, invalid field definitions, and incomplete plans before saving anything. Correction feedback identifies the rejected field and location, preserving the existing required-key check without replaying the rejected plan. The 30-second case deadline still includes the Lite attempt, one bounded correction, and the reserved 3.6 Flash fallback with `minimal` thinking. Previously validated results keep their existing schema and source hash.

Cached analyses created before blank replacement can still contain underscores beside a placeholder. The stored HTML cannot reliably distinguish those versions from deliberately authored underscores, so this fix does not invalidate caches in bulk. For an affected custom template, create a workspace revision from the original reusable source, activate the revision, and select it for case preparation. The new revision runs field identification afresh while existing cases, documents and published versions keep their pinned content.

## Historical exact-anchor observations

The latest activated local version of **Divorce Petition Legal** was version 7, `31721b5e-3301-4030-851b-7f1593810b7c`. The formatted HTML has four decoded text nodes. The largest contains 3,685 characters, with repeated party names and underscore runs. The shorter party sections each contain two matches for the generic bracketed name label. The old compiler rejected such anchors because no location selector existed beyond the node and substring. The production log identifies the error category. The original provider plan was unavailable for inspection.

The exact-anchor compiler at that time checked a zero-based node index and an exact substring, then resolved a one-based occurrence, exact adjacent context, or both. Repeated anchors required enough information to locate a single endpoint. Provider timeouts returned 504 and rejected plans returned 502.

## Manual cases

Run write-path checks only against synthetic clients and a disposable local database. Keep the actual template read-only for comparison. Use a mocked provider for forced failures and retries.

| ID | Scenario | Steps | Expected result |
| --- | --- | --- | --- |
| AI-01 | First case preparation | 1. Select a synthetic client. 2. Enter a divorce case and select a copy of the Divorce Petition Legal template. 3. Wait for field preparation and open the preview. 4. Fill a missing respondent field and create the case. | Preparation completes for a valid plan. The selected client's available profile and case values populate matching fields. Respondent values remain separate. The preview updates and case creation succeeds. |
| AI-02 | Repeated names and other blanks | 1. Prepare a template with the same name label in petitioner and respondent sections and twice for the same person. 2. Include underscore blanks, a markerless label, a currency symbol, and a blank split across inline tags. 3. Preview and finalize with distinct synthetic values. | Selected underscore runs are replaced, including across inline tags. Repeated placeholders share a value for the same fact. Markerless fields are inserted, and signature lines, labels, currency symbols, punctuation and formatting are preserved. |
| AI-03 | Multilingual and multiline text | 1. Prepare Marathi or Hindi source with repeated field labels on separate lines. 2. Supply different values for the applicant and opposite party. 3. Review the preview. | Localized text and labels remain intact. The two parties receive distinct values and repeated fields render consistently. |
| AI-04 | Targeted correction | 1. Mock an unknown reference on the primary model. 2. Check the correction for the reference index and required keys. 3. Have the same model return a complete corrected plan with valid references and inspect `Server-Timing`. | The endpoint succeeds. Two `gemini_ai` calls, one `gemini_retry` call and two `gemini_compile` calls are recorded. |
| AI-05 | Invalid plan protection | 1. Return an unknown reference, two fields claiming the same reference, or a source ID for different HTML. 2. Return an invalid plan on correction and fallback. 3. Inspect template status and preview. | The API returns 502. No partial configuration is saved. Source text, client records and case records are preserved. |
| AI-06 | Provider deadline | 1. Mock a provider that stalls until the preparation budget expires. 2. Inspect the API response, timings and template status. | The API returns 504, records the provider attempt and leaves the template pending. The attempt sequence ends within the preparation budget. |
| AI-07 | Cached preparation | 1. Successfully prepare a synthetic template version. 2. Prepare the same version again from a new case draft. 3. Inspect `Server-Timing`. | The prior field plan is reused and `gemini_ai_calls` is zero. The missing-details form and preview work as before. |
| AI-08 | Cheque Bounce Complaint | 1. Use the synthetic English, Marathi and Hindi fixtures in `tests/test_legal_template_source_references.py`. 2. Inspect the complainant and accused columns, repeated complainant name, markerless cheque date, separate amounts and fillable reference number. 3. Compare the fixed statutory citation and original markup. | Each party and amount stays distinct. The repeated complainant name shares one field. The citation, entities, inline formatting and table remain intact. |
| AI-09 | Reported failure sequence | 1. Return an invalid primary plan. 2. Return HTTP 503 for correction. 3. Run the fallback once with a valid result and once with a delay through the deadline. | The valid 3.6 Flash response compiles with the case-only `minimal` thinking setting. The delayed response returns 504 by the original deadline and leaves the template pending. |
| AI-10 | Source changes mid-request | 1. Edit the synthetic source after analysis begins. 2. Allow a valid response for the earlier snapshot to arrive. | The old source reference plan cannot be used on the edited version. Case preparation also checks the source snapshot before writing. |

## Local measurements

These measurements compare commit `6f46c38` with the initial reference contract, before explicit blank replacement, using synthetic fixtures without contacting Gemini. Sizes are compact UTF-8 JSON bytes for the request body and structured response. Timings are local medians. Preparation includes parsing and building the request. Compilation uses prepared input and includes plan and placeholder validation.

| Fixture | Request bytes, before → after | Response bytes, before → after | Correction request bytes, before → after | Preparation ms, before → after | Compile ms, before → after |
| --- | ---: | ---: | ---: | ---: | ---: |
| English | 4,667 → 3,982 | 1,240 → 851 | 6,727 → 4,564 | 0.294 → 0.449 | 0.333 → 0.312 |
| Marathi | 4,937 → 4,244 | 1,488 → 987 | 7,245 → 4,826 | 0.288 → 0.429 | 0.334 → 0.310 |
| Hindi | 4,924 → 4,255 | 1,435 → 968 | 7,179 → 4,837 | 0.293 → 0.469 | 0.473 → 0.312 |
| English with 42 extra narrative paragraphs | 12,857 → 22,050 | 1,240 → 851 | 14,917 → 22,634 | 1.053 → 5.390 | 0.761 → 0.740 |

Numbering valid positions adds input on long narratives. The request keeps the full text and available boundaries in that case. JSON bytes and local timings do not measure provider tokens, latency or semantic accuracy. Review party roles, dates, amounts and fixed citations in the preview even when every returned position is valid.

## Local commands

Set `DEBUG=false`, `CRON_ENABLED=false`, and `TRASH_CLEANUP_APPLY_ENABLED=false`. Use a migrated disposable local PostgreSQL database for the optional integration tests by setting `VOICEDOCS_TEST_DATABASE_URL` and `VOICEDOCS_TEMPLATE_TEST_DATABASE_URL`.

```powershell
python -m pytest -q tests/test_legal_template_analysis.py tests/test_legal_template_source_references.py tests/test_workspace_field_identification.py tests/test_gemini_quota.py
python -m pytest -q
```

Set the existing `PERFORMANCE_TIMING_ENABLED=true` switch when checking the `Server-Timing` response header. `gemini_ai` covers provider requests, `gemini_retry` covers the provider time spent in retries, and `gemini_compile` covers validation and compilation. Retry time is included in the provider total.

## Historical one-time live verification of exact anchors

The stored template contained a named advocate and chamber attribution. That entire block was removed from an in-memory test copy before the single Gemini request. The original was read under a PostgreSQL read-only transaction. The prompt used only the redacted template text and field-identification instructions.

Gemini returned HTTP 200 with 29 proposed fields. The local verification endpoint returned HTTP 502 because the third insertion failed the strict boundary check. Gemini time was 6,073.75 ms, compilation was 0.94 ms, and elapsed verification time was 7,077.98 ms. The one-request limit was used for this check, so the live correction path remains unverified. The following proposal was rejected as a whole.

- Case fields — `case.court_name`, `case.case_number`, `case.filing_date`, `details.petition_year`
- Petitioner fields — `client.full_name`, `client.date_of_birth`, `client.address`, `details.petitioner_father_name`
- Respondent fields — `details.respondent_full_name`, `details.respondent_father_name`, `details.respondent_age`, `details.respondent_address`
- Marriage and family fields — `details.marriage_date`, `details.place_of_marriage`, `details.matrimonial_address`, `details.number_of_children`, `details.children_names_and_ages`
- Incident fields — `details.cruelty_start_month_year`, `details.cruelty_incident_date`, `details.police_station_name`, `details.complaint_number`
- Maintenance fields — `details.monthly_maintenance_amount`, `details.permanent_maintenance_amount`, `details.lump_sum_amount`
- Verification fields — `details.verification_start_paragraph`, `details.verification_end_paragraph_1`, `details.verification_end_paragraph_2`, `details.verification_day`, `details.verification_month`

The prompt now explicitly calls for the full partially printed year marker and distinguishes a birth date from an age. The mocked correction test checks the full-marker requirement.

## Historical exact-template replay

The reported production request returned 504 after 36,947.40 ms and recorded zero Gemini calls. A local replay used the exact saved HTML and controlled provider delays. The legacy path took 37.27 seconds and returned 504 after switching models. The revised path took 9.63 seconds and returned 200 after one correction on the primary model. The timing header recorded two provider calls, one retry, and two compilations. Reusing the completed analysis took 4.42 ms and recorded zero provider calls. The replay checked distinct petitioner and respondent name placements, the partly printed year, and preservation of the original database record. These replay timings reflect mocked provider delays.

The complete backend regression suite passed 738 tests and 3 subtests. A separate local pass validated all 298 built-in template field schemas.
