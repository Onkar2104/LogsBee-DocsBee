# DocsBee template and version deletion verification

Use local feature-branch builds, a disposable PostgreSQL database, synthetic organizations and files, and a dedicated Google Drive test account. Leave destructive CRON and content-expiration settings off for ordinary development. For an apply-path walkthrough, enable cleanup only on a disposable, isolated instance connected to the dedicated test account. Record the date and evidence for each manual run.

| ID | Feature | Preconditions | Steps | Expected result | Actual result | Status |
| --- | --- | --- | --- | --- | --- | --- |
| TD-01 | Phase 1 · Template Trash and restore | Custom template with two versions and admin access | 1. Open Templates in grid view. 2. Choose Delete and confirm in the themed dialog. 3. Open Trash → Templates and restore the template. 4. Switch the library to list view. | The template leaves the library, appears once in Trash, then returns with both versions accessible. Library views remain usable. | Pending | Not run |
| TD-02 | Phase 1 · Independent version history | A custom template with two versions | 1. Trash version 2. 2. Trash the parent. 3. Restore the parent. 4. Open its history and Trash. 5. Restore version 2. | Version 1 stays available after parent restoration. Version 2 stays in Trash until restored separately. | Pending | Not run |
| TD-03 | Phase 1 · Permissions and system templates | Two synthetic organizations and a non-admin user | 1. Open Trash as the non-admin. 2. Call the deletion API against the other organization’s template as an admin. 3. Try deletion against a system template. | Non-admin template management returns 403. Other-organization and system targets are unavailable to organization management. | Pending | Not run |
| TD-04 | Phase 2 · Database-only deletion and numbering | An unbacked, unreferenced template with versions 1 and 2 | 1. Trash and permanently delete version 2. 2. Create a version in the same language. 3. Trash and permanently delete the template. | Permanent deletions return 204. The newly created version is 3. Remaining template rows disappear only when the whole template is purged. | Pending | Not run |
| TD-05 | Phase 2 · References and existing case workflow | A synthetic case and generated document use version 1 | 1. Trash version 1 and try to select it for a new case. 2. Open the existing case, update its details, and open its document. 3. Archive the case and trash the document. 4. Try permanent deletion of version 1 and of the parent. | New case selection excludes the version. The existing case and document work while available. Archived case and trashed document references still block permanent deletion of both targets. | Pending | Not run |
| TD-06 | Phase 2 · Private Drive backup and whole-template cleanup | Three versions, two private verified test Drive backups and one database fallback | 1. Trash the parent. 2. Select Delete permanently twice via the API. 3. Refresh Trash. 4. Run isolated CRON apply passes until completed. 5. Compare file IDs and database rows. | Requests return 202. Trash shows queued and in-progress states. The two verified files are removed and all database versions finalize together. Unrelated Drive files remain. | Pending | Not run |
| TD-07 | Phase 2 · Shared and mismatched files | Synthetic Drive file shared with a second test user, or a database alias to a test backup | 1. Trash the applicable item. 2. Request deletion. 3. Run isolated cleanup. 4. Verify the remote file and inspect Trash. | A database alias blocks the request. A Drive share or identity mismatch blocks the worker. Files remain accessible to their authorized users. | Pending | Not run |
| TD-08 | Phase 2 · Disconnect, retry and cancel | Dedicated Drive connection and a queued test template | 1. Disconnect Drive before running cleanup. 2. Run isolated cleanup once. 3. Refresh Trash and check Retry cleanup and Restore. 4. Reconnect the original account and retry. 5. Repeat with a second item and restore it before cleanup begins. | Disconnection is shown in Trash and retried with backoff. Reconnection allows deletion. Restoring the second item cancels its unused job and leaves its Drive file in place. | Pending | Not run |
| TD-09 | Phase 2 · Interrupted cleanup | Development instance with a mocked provider and injectable DB failure | 1. Queue a template. 2. Return a provider timeout or 429. 3. Restart the worker. 4. Retry with an acknowledged delete and fail the database finalization. 5. Retry again. 6. Repeat with a bare 404 after an interrupted attempt. | Temporary failures back off. Started work blocks restoration. A stored receipt survives finalization failure, and retry finalizes without a second remote deletion. A bare 404 leaves the item in Trash for review. | Pending | Not run |
| TD-10 | Phase 3 · CRON dry run and 30-day expiry | Isolated fixtures aged 29 and 31 days, including a referenced old item and an old Drive-backed item | 1. Turn on CRON and the Trash job with apply off. 2. Trigger the authenticated Trash job. 3. Compare database and Drive state against the inventory. 4. Enable apply only on the isolated instance and repeat. | Dry run records candidates and due jobs without changes. Apply purges or queues eligible old items, retains protected and recent items, and still reports document, formatted-version and audio cleanup. | Pending | Not run |
| TD-11 | Phase 3 · 15-day fallback expiry | An isolated fixture whose unbacked template fallback has expired | 1. Open Trash and inspect the explanation. 2. Try restoration via the API. 3. Permanently delete the item if unreferenced. | Trash explains content expiry and disables Restore for a fully expired item. The API returns 410 for restoration. Permanent deletion remains available when eligible. | Pending | Not run |
| TD-12 | Phase 4 · Appearance, loader and errors | At least 11 Trash entries on a narrow and a wide viewport | 1. Toggle light and dark themes. 2. Open a confirmation and press Escape. 3. Delete the only item on page 2. 4. Trigger a protected action using a stale tab. | The themed dialog closes without deletion. The list remains responsive and returns to page 1 with up to 10 rows. The loader and API error are visible in the page. | Edge smoke test with a mocked API verified widths at 390 px, both themes, Escape cancellation, pending and failure states, retry, and pagination. Wide viewport and stale-tab error walkthroughs still pending. | Partial pass |
| TD-13 | Phase 4 · Case creation and AI workflow | A synthetic case and an active, usable template with fields | 1. Open case creation and choose the template. 2. Open the preview. 3. Verify profile and case values fill automatically. 4. Fill missing values and finish the draft. 5. Open the template editor. | Active template selection, AI field preparation, preview, missing inputs and editing still follow the existing workflow. | Pending | Not run |

## Local commands

From the backend, set `DEBUG=false`, `CRON_ENABLED=false` and `TRASH_CLEANUP_APPLY_ENABLED=false`. Set `DATABASE_URL`, `VOICEDOCS_TEST_DATABASE_URL` and `VOICEDOCS_TEMPLATE_TEST_DATABASE_URL` to a disposable local PostgreSQL database ending in `_test`. The storage integration tests use temporary schemas and mock Google Drive.

```powershell
python -m alembic heads
python -m alembic current
python -m alembic upgrade head
python -m alembic check
python -m pytest -q tests/test_template_trash_cleanup.py tests/test_postgres_template_deletion.py
python -m pytest -q
```

Run the frontend checks from the `voicedocs` directory.

```powershell
npm.cmd run lint
npm.cmd test
npm.cmd run build
```

## Release prerequisites

Apply migrations through `0045_template_cleanup_processing` before releasing the API and Trash UI. Use the existing authenticated `trash-cleanup` job and verify queue inventory with apply off before approving apply. The existing apply flag covers both scheduled expiry and processing manually queued Drive deletions. Run the dedicated Drive test-account checklist before enabling destructive cleanup.

When Drive has acknowledged deletion and the receipt is stored, retry only finalizes the database. If the process loses the acknowledgement before persisting it and Drive later returns 404, keep the item and investigate access with the original storage owner. Drive preflight sees permissions at the time of the metadata check. Review concurrent sharing outside DocsBee during rollout validation. [Google Drive error reference](https://developers.google.com/workspace/drive/api/guides/handle-errors#404_errors)

## Files changed

Backend

- `alembic/versions/0045_template_cleanup_processing.py`
- `app/api/routes/internal_jobs.py`, `app/api/routes/legal_templates.py`
- `app/models/__init__.py`, `app/models/legal_template.py`, `app/repositories/legal_template_repository.py`
- `app/services/case_supporting_preview.py`, `app/services/content_backup_worker.py`, `app/services/google_drive_service.py`
- `app/services/legal_template_management.py`, `app/services/legal_template_translation.py`, `app/services/legal_template_versions.py`, `app/services/legal_template_workspace.py`
- `app/services/template_drive_cleanup.py`, `app/services/template_drive_cleanup_queue.py`, `app/services/template_trash_cleanup.py`, `app/services/verified_template_cleanup.py`
- `docs/TEMPLATE_DELETION_VERIFICATION.md`
- `tests/test_content_storage_lifecycle.py`, `tests/test_cron_dispatch.py`, `tests/test_legal_template_api.py`, `tests/test_legal_template_formatting.py`, `tests/test_legal_template_foundation.py`, `tests/test_legal_template_workspace.py`, `tests/test_postgres_storage_concurrency.py`, `tests/test_postgres_template_deletion.py`, `tests/test_storage_worker_regression.py`, `tests/test_template_trash_cleanup.py`

Frontend

- `voicedocs/src/features/templates/templatesApi.js`, `voicedocs/src/features/templates/templateTrashState.js`
- `voicedocs/src/pages/TrashPage.jsx`, `voicedocs/tests/templateTrash.test.mjs`
