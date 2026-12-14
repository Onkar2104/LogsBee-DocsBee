"""Exercise CRON routing without deleting data, contacting Drive or sending mail."""
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import HTTPException

from app.api.routes import internal_jobs as jobs
from app.services import content_backup_worker, content_retention_worker
from app.services import content_retention_notices, reminder_worker, verified_content_cleanup
from app.services import template_drive_cleanup_queue, template_trash_cleanup


FLAGS = {
    "backup": "cron_backup_enabled",
    "expire-content": "cron_content_expiration_enabled",
    "retention-notifications": "cron_expiration_notifications_enabled",
    "trash-cleanup": "cron_trash_cleanup_enabled",
    "payment-reminders": "cron_payment_reminders_enabled",
}


@pytest.fixture
def context(monkeypatch):
    monkeypatch.setattr(jobs.settings, "cron_enabled", True)
    monkeypatch.setattr(jobs.settings, "cron_secret", "test-secret-" + "x" * 32)
    for flag in FLAGS.values():
        monkeypatch.setattr(jobs.settings, flag, False)
    monkeypatch.setattr(jobs.settings, "payment_reminder_worker_enabled", False)
    monkeypatch.setattr(jobs.settings, "content_expiration_apply_enabled", False)
    monkeypatch.setattr(jobs.settings, "trash_cleanup_apply_enabled", False)
    monkeypatch.setattr(jobs.settings, "verified_content_cleanup_enabled", False)
    engine = MagicMock()
    lock = engine.connect.return_value.__enter__.return_value
    lock.execute.return_value.scalar.return_value = True
    session = MagicMock()
    monkeypatch.setattr(jobs, "engine", engine)
    monkeypatch.setattr(jobs, "SessionLocal", session)
    return engine, lock, session, "Bearer " + jobs.settings.cron_secret


@pytest.mark.parametrize("job", list(FLAGS))
def test_each_job_disabled_independently(context, job):
    engine, _, session, auth = context
    with pytest.raises(HTTPException) as error:
        jobs.run_job(job, auth)
    assert error.value.status_code == 503
    engine.connect.assert_not_called()
    session.assert_not_called()


def test_unknown_job(context):
    engine, _, _, auth = context
    with pytest.raises(HTTPException) as error:
        jobs.run_job("unknown", auth)
    assert error.value.status_code == 404
    engine.connect.assert_not_called()


def test_short_secret_rejected(context, monkeypatch):
    engine, _, _, _ = context
    monkeypatch.setattr(jobs.settings, "cron_secret", "short")
    with pytest.raises(HTTPException) as error:
        jobs.run_job("backup", "Bearer short")
    assert error.value.status_code == 401
    engine.connect.assert_not_called()


def test_expiration_defaults_to_dry_run(context, monkeypatch):
    _, lock, session, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["expire-content"], True)
    worker = Mock(return_value={"dry_run": True, "candidates": {"documents": 2}})
    monkeypatch.setattr(content_retention_worker, "expire_unbacked_content", worker)
    response = jobs.run_job("expire-content", auth)
    worker.assert_called_once_with(session.return_value.__enter__.return_value, dry_run=True)
    assert response["result"]["dry_run"] is True
    assert "pg_advisory_unlock" in str(lock.execute.call_args.args[0])


def test_backup_does_not_clear_when_cleanup_disabled(context, monkeypatch):
    _, _, session, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["backup"], True)
    worker = Mock(return_value={"total": 0})
    cleanup = Mock(side_effect=AssertionError("Cleanup must be disabled"))
    monkeypatch.setattr(content_backup_worker, "run_backup", worker)
    monkeypatch.setattr(verified_content_cleanup, "run_verified_cleanup", cleanup)
    result = jobs.run_job("backup", auth)
    worker.assert_called_once_with(session.return_value.__enter__.return_value)
    cleanup.assert_not_called()
    assert result["result"] == {"total": 0}


def test_retention_notification_dispatch(context, monkeypatch):
    _, _, session, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["retention-notifications"], True)
    worker = Mock(return_value={"created": 0})
    monkeypatch.setattr(content_retention_notices, "generate_retention_notices", worker)
    assert jobs.run_job("retention-notifications", auth)["status"] == "finished"
    worker.assert_called_once_with(session.return_value.__enter__.return_value)


@pytest.mark.parametrize("apply", [False, True])
def test_trash_dispatch_mocked(context, monkeypatch, apply):
    _, _, session, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["trash-cleanup"], True)
    monkeypatch.setattr(jobs.settings, "trash_cleanup_apply_enabled", apply)
    worker = Mock(return_value={"dry_run": not apply})
    monkeypatch.setattr(jobs.DocumentService, "purge_expired_trash", worker)
    templates = Mock(return_value={"eligible": 2})
    drive = Mock(return_value={"due": 1})
    monkeypatch.setattr(template_trash_cleanup.TemplateTrashCleanup, "run_expired", templates)
    monkeypatch.setattr(template_drive_cleanup_queue, "run_pending", drive)
    result = jobs.run_job("trash-cleanup", auth)
    assert result["status"] == "finished"
    assert result["result"]["dry_run"] is not apply
    assert result["result"]["template_cleanup"] == {"eligible": 2}
    assert result["result"]["template_drive_cleanup"] == {"due": 1}
    for handler in (worker, templates, drive):
        handler.assert_called_once_with(session.return_value.__enter__.return_value, dry_run=not apply)


def test_trash_worker_reports_an_existing_run(context, monkeypatch):
    _, lock, session, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["trash-cleanup"], True)
    lock.execute.return_value.scalar.return_value = False
    assert jobs.run_job("trash-cleanup", auth) == {"status": "already_running", "job": "trash-cleanup"}
    session.assert_not_called()


def test_payment_requires_worker_flag(context, monkeypatch):
    engine, _, _, auth = context
    monkeypatch.setattr(jobs.settings, FLAGS["payment-reminders"], True)
    worker = Mock()
    monkeypatch.setattr(reminder_worker, "run_once", worker)
    with pytest.raises(HTTPException) as error:
        jobs.run_job("payment-reminders", auth)
    assert error.value.status_code == 503
    engine.connect.assert_not_called()
    worker.assert_not_called()
    monkeypatch.setattr(jobs.settings, "payment_reminder_worker_enabled", True)
    assert jobs.run_job("payment-reminders", auth)["status"] == "finished"
    worker.assert_called_once_with()
