# AI template field identification verification

## Root cause

The latest activated local version of **Divorce Petition Legal** was version 7, `31721b5e-3301-4030-851b-7f1593810b7c`. The formatted HTML has four decoded text nodes. The largest contains 3,685 characters, with repeated party names and underscore runs. The shorter party sections each contain two matches for the generic bracketed name label. The old compiler rejected such anchors because no location selector existed beyond the node and substring. The production log identifies the error category. The original provider plan was unavailable for inspection.

The compiler now checks a zero-based node index and an exact anchor, then resolves a one-based occurrence, exact adjacent context, or both. Repeated anchors require enough information to locate a single endpoint. The compiler preserves markup and entities outside inserted fields and checks the entire plan before allowing it to be saved. During case preparation, Gemini gets one targeted correction using the same model before fallback, within the existing models and a 30-second preparation budget. Provider timeouts return 504 and rejected plans return 502.

## Manual cases

Run write-path checks only against synthetic clients and a disposable local database. Keep the actual template read-only for comparison. Use a mocked provider for forced failures and retries.

| ID | Scenario | Steps | Expected result |
| --- | --- | --- | --- |
| AI-01 | First case preparation | 1. Select a synthetic client. 2. Enter a divorce case and select a copy of the Divorce Petition Legal template. 3. Wait for field preparation and open the preview. 4. Fill a missing respondent field and create the case. | Preparation completes for a valid plan. The selected client's available profile and case values populate matching fields. Respondent values remain separate. The preview updates and case creation succeeds. |
| AI-02 | Repeated names and other blanks | 1. Prepare a template with the same name label in petitioner and respondent sections and twice for the same person. 2. Include a partly printed year, underscore blanks, and an address in a table cell. 3. Preview the result with distinct synthetic names and a year. | Each party's placeholders occur at the intended endpoints. Repeated placeholders for the same fact share a value. The original blanks, formatting, table and source text remain in place. |
| AI-03 | Multilingual and multiline text | 1. Prepare Marathi or Hindi source with repeated field labels on separate lines. 2. Supply different values for the applicant and opposite party. 3. Review the preview. | Localized text and labels remain intact. The two parties receive distinct values and repeated fields render consistently. |
| AI-04 | Targeted correction | 1. Mock an ambiguous anchor on the primary model. 2. Have the same model return a complete corrected plan with the right occurrence and exact context. 3. Inspect the endpoint and `Server-Timing`. | The endpoint succeeds. Two `gemini_ai` calls, one `gemini_retry` call and two `gemini_compile` calls are recorded. The fallback model is unnecessary. |
| AI-05 | Invalid plan protection | 1. Return a missing anchor, an out-of-range occurrence, or contradictory context. 2. Return an invalid plan on correction and fallback. 3. Inspect template status and preview. | The API returns 502. No partial configuration is saved. Source text, client records and case records are preserved. |
| AI-06 | Provider deadline | 1. Mock a provider that stalls until the preparation budget expires. 2. Inspect the API response, timings and template status. | The API returns 504, records the provider attempt and leaves the template pending. The attempt sequence ends within the preparation budget. |
| AI-07 | Cached preparation | 1. Successfully prepare a synthetic template version. 2. Prepare the same version again from a new case draft. 3. Inspect `Server-Timing`. | The prior field plan is reused and `gemini_ai_calls` is zero. The missing-details form and preview work as before. |

## Local commands

Set `DEBUG=false`, `CRON_ENABLED=false`, and `TRASH_CLEANUP_APPLY_ENABLED=false`. Use a migrated disposable local PostgreSQL database for the optional integration tests by setting `VOICEDOCS_TEST_DATABASE_URL` and `VOICEDOCS_TEMPLATE_TEST_DATABASE_URL`.

```powershell
python -m pytest -q tests/test_legal_template_analysis.py tests/test_workspace_field_identification.py tests/test_performance_middleware.py
python -m pytest -q
```

Set the existing `PERFORMANCE_TIMING_ENABLED=true` switch when checking the `Server-Timing` response header. `gemini_ai` covers provider requests, `gemini_retry` covers the provider time spent in retries, and `gemini_compile` covers validation and compilation. Retry time is included in the provider total.

## One-time live verification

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

## Exact-template replay

The reported production request returned 504 after 36,947.40 ms and recorded zero Gemini calls. A local replay used the exact saved HTML and controlled provider delays. The legacy path took 37.27 seconds and returned 504 after switching models. The revised path took 9.63 seconds and returned 200 after one correction on the primary model. The timing header recorded two provider calls, one retry, and two compilations. Reusing the completed analysis took 4.42 ms and recorded zero provider calls. The replay checked distinct petitioner and respondent name placements, the partly printed year, and preservation of the original database record. These replay timings reflect mocked provider delays.

The complete backend regression suite passed 738 tests and 3 subtests. A separate local pass validated all 298 built-in template field schemas.
