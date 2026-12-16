# VoiceDocs scheduled jobs: deployment runbook

## Before deployment

- Finish backend pytest, Alembic check, frontend lint/build and manual case-template creation.
- Back up production PostgreSQL and verify restore readiness. Local content migration is not evidence of production migration. Review production storage inventory before enabling cleanup.
- Review the actual deployment branch and database URL for both backends. Never copy local database URLs or secrets into production.
- Keep all production jobs disabled until approval. No changes to production data or branch merges are implied by this document.

## Render backend configuration

Generate a fresh production CRON secret (at least 32 characters; e.g. Python secrets.token_hex(32)). Store privately. Keep VOICEDOCS_REMINDER_SERVICE_TOKEN separate and identical across the identity and VoiceDocs services.

Runtime CRON configuration is documented in env/.env.cron.example. Locally copy it to env/.env.cron (ignored by Git). Existing root .env and .env.cron files remain supported when corresponding files in env/ are absent; env/.env.cron wins over env/.env in the default configuration, and Render process environment variables win over both. An explicit VOICEDOCS_ENV_FILE selection does not load the default local CRON file. Set VOICEDOCS_CRON_ENV_FILE only when the intended matching file is needed. On Render set runtime flags in the dashboard, not a committed secret file.

Initial flags:

```env
CRON_ENABLED=false
CRON_BACKUP_ENABLED=false
CRON_CONTENT_EXPIRATION_ENABLED=false
CRON_EXPIRATION_NOTIFICATIONS_ENABLED=false
CRON_TRASH_CLEANUP_ENABLED=false
CRON_PAYMENT_REMINDERS_ENABLED=false
CONTENT_RETENTION_DAYS=15
CONTENT_EXPIRATION_APPLY_ENABLED=false
VERIFIED_CONTENT_CLEANUP_ENABLED=false
TRASH_CLEANUP_APPLY_ENABLED=false
PAYMENT_REMINDER_WORKER_ENABLED=false
PAYMENT_REMINDER_EMAIL_ENABLED=false
PAYMENT_REMINDER_WHATSAPP_ENABLED=false
PAYMENT_EMAIL_ENABLED=false
```

Use the existing Mailjet HTTPS provider for production email if approved; configure verified sender and credentials. SMTP remains an option for local development. Do not send customer messages as a smoke test.

## GitHub Actions configuration

Backend repository Settings > Secrets and variables > Actions:

Secrets:
- VOICEDOCS_BACKEND_URL: production HTTPS backend origin, no /api.
- VOICEDOCS_CRON_SECRET: production CRON_SECRET.

Variables:
- VOICEDOCS_CRON_ACTIVE: false
- VOICEDOCS_CRON_MANUAL_ENABLED: false
- VOICEDOCS_CRON_ENABLED_JOBS: []

The workflow runs only on main. GitHub requires workflow_dispatch and schedule workflows on the default branch; verify this before release. Feature branch commits do not activate it.

## Staged production verification (approval required)

1. Deploy reviewed code with flags off. Verify service health, login, data and migrations.
2. Set CRON_ENABLED=true and enable only CRON_CONTENT_EXPIRATION_ENABLED and CRON_TRASH_CLEANUP_ENABLED. Keep both APPLY switches false.
3. Set VOICEDOCS_CRON_MANUAL_ENABLED=true and VOICEDOCS_CRON_ENABLED_JOBS to ["expire-content","trash-cleanup"]. Leave VOICEDOCS_CRON_ACTIVE=false.
4. Manually dispatch each permitted job. Verify finished status and dry_run=true in endpoint response via an authenticated private request. Check logs for errors. Unauthorized calls must fail.
5. Review candidate counts and existing production Drive backups. Only with approval enable backup and retention notifications; these write metadata/files or notifications. Verify real eligible backup using disposable test content and inspect readback.
6. Payment reminder dry-run and controlled test recipient verification precede enabling actual customer delivery. Respect consent and account preferences. Keep other channels disabled unless approved.
7. Activate recurring jobs only after approving the allowlist, execution budget, and schedule. Destructive apply flags require separate approval and verified backups.

## Schedule (IST)

Backup every six hours at 05:37, 11:37, 17:37, 23:37 IST; payment reminders every six hours at 00:12, 06:12, 12:12, 18:12 IST; expiration 01:42; retention notices 09:00; Trash 02:00. GitHub cron expressions are UTC. Schedules may be delayed or skipped; per-job concurrency and backend locks are not a durable queue. A successful already_running response means no new job executed. Requests may time out while a server operation continues. Do not blindly retry POST requests.

## Change timing without changing backend code

Copy env/.env.cron.example to env/.env.cron if absent. Edit the five *_SCHEDULE expressions in env/.env.cron (UTC). Supported expressions use a fixed numeric minute and either a fixed hour, * or */N, followed by * * *. Different jobs must use distinct expressions. Run:

```powershell
python scripts/generate_cron_workflow.py
python scripts/generate_cron_workflow.py --check
git diff -- .github/workflows/voicedocs-cron.yml
```

Commit only the generated workflow and merge the reviewed change to main. Do not commit env/.env.cron. GitHub Actions cannot read local or Render dotenv schedule changes automatically. The example describes defaults, not necessarily a subsequently customized schedule. Default 330 runs per 30 days; at 2 billed minutes/run this is 660 minutes, excluding other workflows and longer requests. Configure a zero additional-spend budget with stop usage where supported; monitor actual usage. Do not enable a paid Render cron service. Keep scheduler variables false until approved.

## Monitoring and rollback

Inspect Actions runs and Render logs. Backup and Trash results expose failure counters; payment delivery ledger must be reviewed separately. Verify email acceptance is not proof of inbox delivery. Monitor runner usage and hosting limits before activating high-frequency schedules. Free hosting does not guarantee uptime or zero cost.

To stop future scheduling set VOICEDOCS_CRON_ACTIVE=false, VOICEDOCS_CRON_MANUAL_ENABLED=false, VOICEDOCS_CRON_ENABLED_JOBS=[] and CRON_ENABLED=false on Render. Restart/redeploy as necessary. Already running jobs may continue; investigate before retrying. Do not assume rollback can recover a permanently deleted Drive file.

The payment reminder dispatch inherits `EMAIL_DELIVERY_MODE` from the API process. For a standalone reminder worker, leave the overrides in `env/.env.cron.example` commented to inherit the application profile, or set the complete external configuration for that process. The job keeps its existing consent, eligibility, day offsets and durable delivery claims.
