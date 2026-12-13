"""Template deletion integration coverage using PostgreSQL and mocked Google Drive."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.api.dependencies.current_user import get_current_user
from app.api.routes.legal_templates import router
from app.db.session import get_db
from app.models.client import Client, ClientCase, utc_now
from app.models.document import Document
from app.models.google_drive import GoogleDriveConnection
from app.models.legal_template import LegalTemplate, LegalTemplateVersion, TemplateDriveCleanupJob as Job
from app.services import content_backup_worker as backup
from app.services import template_drive_cleanup_queue as queue
from app.services.case_template_completion import CaseTemplateCompletion
from app.services.google_drive_service import GoogleDriveService
from app.services.legal_template_management import LegalTemplateManagement as Management
from app.services.legal_template_versions import LegalTemplateVersions
from app.services.template_trash_cleanup import TemplateTrashCleanup
from test_legal_template_api import user, version_data
from test_postgres_storage_concurrency import pg  # noqa: F401 - shared isolated schema fixture

EMAIL = "template-deletion@example.test"
SHA = "a" * 64


def seed(db, actor, *, age=None, backed=(), count=1, system=False):
    tid = uuid4()
    owner = UUID(actor.id)
    template = LegalTemplate(
        id=tid, account_id=None if system else UUID(actor.account_id),
        name="Synthetic template", template_key=str(tid), template_scope="system" if system else "custom",
        template_kind="primary", legal_category="family-matrimonial-law", case_type="divorce-petition-draft",
        document_type="divorce-petition-draft", created_by=owner, status="published",
        deleted_at=None if age is None else utc_now() - timedelta(days=age))
    db.add(template)
    db.flush()
    versions = []
    for number in range(1, count + 1):
        vid = uuid4()
        db.add(LegalTemplateVersion(
            id=vid, template_id=tid, language_code="en", version_number=number, storage_owner_user_id=owner,
            content_html="<p>Synthetic template</p>", original_content_html="<p>Synthetic template</p>",
            field_schema={"schema_version": 1, "fields": []}, activated_at=utc_now(),
            analysis_status="completed", analysis_content_hash="synthetic", analyzed_at=utc_now(),
            canonical_drive_file_id=vid.hex if number in backed else None,
            canonical_content_sha256=SHA if number in backed else None))
        versions.append(vid)
    db.commit()
    return tid, versions


def connect(db, actor):
    db.add(GoogleDriveConnection(user_id=UUID(actor.id), google_email=EMAIL,
                                encrypted_refresh_token="synthetic", recordings_folder_id="synthetic"))
    db.commit()


@pytest.fixture
def drive(monkeypatch):
    files, deleted, failures = {}, [], {}
    def respond(request):
        fid = request.url.path.rsplit("/", 1)[-1]
        if (request.method, fid) in failures:
            return httpx.Response(failures[request.method, fid], json={"error": {"message": "private provider details"}})
        if fid not in files:
            return httpx.Response(404)
        if request.method == "DELETE":
            deleted.append(fid)
            del files[fid]
            return httpx.Response(204)
        assert request.method == "GET"
        return httpx.Response(200, json=files[fid])
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(GoogleDriveService, "_http_client", lambda: client)
        monkeypatch.setattr(GoogleDriveService, "_access_token", lambda db, connection: "synthetic-access-token")
        yield files, deleted, failures


def remote(files, vid, **overrides):
    files[vid.hex] = {
        "id": vid.hex, "ownedByMe": True, "owners": [{"emailAddress": EMAIL}],
        "mimeType": "application/json", "shared": False, "trashed": False,
        "capabilities": {"canDelete": True}, "sha256Checksum": SHA,
        "appProperties": {"resource_id": str(vid), "sha256": SHA},
    } | overrides


@pytest.fixture
def api(pg):
    actor = user(True)
    app = FastAPI()
    app.include_router(router, prefix="/api")
    def database():
        with Session(pg) as db:
            yield db
    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: actor
    with TestClient(app) as client:
        yield actor, client


def test_restore_independent_versions_and_never_reuse_numbers(pg, api):
    actor, client = api
    with Session(pg) as db:
        tid, (v1, v2) = seed(db, actor, count=2)
    path = f"/api/templates/{tid}"
    assert client.delete(f"{path}/versions/{v2}").status_code == 204
    assert client.get(f"{path}/versions/{v2}?include_managed=true").status_code == 404
    assert client.get(f"{path}/versions/{v1}?include_managed=true").status_code == 200
    assert client.delete(path).status_code == 204
    assert client.get("/api/templates/trash").json()["items"][0]["kind"] == "template"
    assert client.post(f"{path}/restore").status_code == 204
    assert client.get("/api/templates/trash").json()["items"][0]["id"] == str(v2)
    assert client.post(f"{path}/versions/{v2}/restore").status_code == 204
    assert client.get(f"{path}/versions/{v2}?include_managed=true").status_code == 200
    assert client.delete(f"{path}/versions/{v2}").status_code == 204
    assert client.delete(f"{path}/versions/{v2}/permanent").status_code == 204
    response = client.post(f"{path}/versions", json=version_data().model_dump(mode="json"))
    assert (response.status_code, response.json()["version_number"]) == (201, 3)
    assert client.delete(path).status_code == 204
    assert client.delete(f"{path}/permanent").status_code == 204
    assert client.get("/api/templates/trash").json()["items"] == []


def test_admin_scope_system_and_active_protection(pg, api):
    actor, client = api
    with Session(pg) as db:
        tid, _ = seed(db, actor)
        other, _ = seed(db, user(True), age=1)
        system, (version,) = seed(db, actor, system=True)
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 409
    assert client.delete(f"/api/templates/{other}/permanent").status_code == 404
    assert client.post(f"/api/templates/{other}/restore").status_code == 404
    assert client.delete(f"/api/templates/{system}").status_code == 404
    assert client.delete(f"/api/templates/{system}/versions/{version}/permanent").status_code == 404
    actor.role.name = "user"
    assert client.get("/api/templates/trash").status_code == 403
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 403


def seed_case(db, actor, vid):
    owner, account, cid, case_id, doc_id = UUID(actor.id), UUID(actor.account_id), uuid4(), uuid4(), uuid4()
    db.add(Client(id=cid, account_id=account, first_name="Test", last_name="Client",
                  phone_number="9000000001", created_by=owner))
    db.flush()
    db.add(ClientCase(id=case_id, client_id=cid, account_id=account, case_title="Test case",
                      created_by=owner, case_type="divorce-petition-draft", legal_category="family-matrimonial-law",
                      primary_template_version_id=vid, document_language="en",
                      template_completion_status="draft"))
    db.flush()
    db.add(Document(id=doc_id, account_id=account, client_id=cid, case_id=case_id, owner_user_id=owner,
                    title="Test document", content="<p>Test</p>", document_language="en",
                    is_primary_case_document=True, template_version_id=vid, source_type="template"))
    db.commit()
    return case_id, doc_id


def test_existing_case_and_deleted_document_are_protected(pg, api):
    actor, client = api
    actor.permission_codes += ["cases.update"]
    with Session(pg) as db:
        tid, (vid, _) = seed(db, actor, count=2)
        case_id, doc_id = seed_case(db, actor, vid)
    base = f"/api/templates/{tid}"
    assert client.delete(f"{base}/versions/{vid}").status_code == 204
    assert client.delete(base).status_code == 204
    with Session(pg) as db:
        assert CaseTemplateCompletion.inspect(db, actor, case_id)
        assert CaseTemplateCompletion.update(db, actor, case_id, {}) is not None
        db.get(Document, doc_id).is_deleted = True
        db.get(ClientCase, case_id).is_archived = True
        db.commit()
    assert client.delete(f"{base}/permanent").status_code == 409
    item = client.get("/api/templates/trash").json()["items"][0]
    assert set(item["deletion_blockers"]) == {"document_reference", "case_reference"}
    with Session(pg) as db:
        assert db.scalar(select(func.count()).select_from(LegalTemplateVersion)) == 2


def test_queue_duplicates_cancellation_and_finalization(pg, api, drive):
    actor, client = api
    files, deleted, _ = drive
    with Session(pg) as db:
        tid, (v1, v2, local) = seed(db, actor, age=1, count=3, backed=(1, 2))
        connect(db, actor)
    remote(files, v1)
    remote(files, v2)
    path = f"/api/templates/{tid}"
    for _ in range(2):
        response = client.delete(path + "/permanent")
        assert (response.status_code, response.json()) == (202, {"status": "queued"})
    assert deleted == []
    item = client.get("/api/templates/trash").json()["items"][0]
    assert item["can_restore"] and item["cleanup"]["status"] == "pending"
    with Session(pg) as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 2
    assert client.post(path + "/restore").status_code == 204
    with Session(pg) as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 0
    assert client.delete(path).status_code == 204
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False, limit=1)["remote_deleted"] == 1
        assert all(db.get(LegalTemplateVersion, vid) for vid in (v1, v2, local))
    assert client.post(path + "/restore").status_code == 409
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
        assert db.get(LegalTemplate, tid) is None
        assert db.scalar(select(func.count()).select_from(Job)) == 0
    assert set(deleted) == {v1.hex, v2.hex}
    assert client.get("/api/templates/trash").json()["items"] == []


def test_individual_drive_version_retains_siblings_and_can_cancel_before_start(pg, api, drive):
    actor, client = api
    files, deleted, _ = drive
    with Session(pg) as db:
        tid, (v1, v2) = seed(db, actor, count=2, backed=(2,))
        connect(db, actor)
    remote(files, v2)
    path = f"/api/templates/{tid}/versions/{v2}"
    assert client.delete(path).status_code == 204
    assert client.delete(path + "/permanent").status_code == 202
    assert client.post(path + "/restore").status_code == 204
    assert client.delete(path).status_code == 204
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
        assert db.get(LegalTemplateVersion, v1) is not None
        assert db.get(LegalTemplateVersion, v2) is None
        assert db.get(LegalTemplate, tid) is not None
    assert deleted == [v2.hex]


@pytest.mark.parametrize(("overrides", "code"), [
    ({"ownedByMe": False}, "drive_identity_or_ownership_mismatch"),
    ({"shared": True}, "drive_file_shared"),
    ({"appProperties": {"resource_id": "other", "sha256": SHA}}, "drive_identity_or_ownership_mismatch"),
    ({"sha256Checksum": "b" * 64}, "drive_checksum_mismatch"),
    ({"capabilities": {"canDelete": False}}, "drive_identity_or_ownership_mismatch"),
])
def test_any_invalid_backup_blocks_all_files_before_cleanup(pg, api, drive, overrides, code):
    actor, client = api
    files, deleted, _ = drive
    with Session(pg) as db:
        tid, (v1, v2) = seed(db, actor, age=1, count=2, backed=(1, 2))
        connect(db, actor)
    remote(files, v1)
    remote(files, v2, **overrides)
    path = f"/api/templates/{tid}"
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["blocked"] == 1
    state = client.get("/api/templates/trash").json()["items"][0]["cleanup"]
    assert state == {"status": "failed", "error_code": code, "can_restore": True, "can_retry": True}
    assert deleted == []
    assert client.post(path + "/restore").status_code == 204


def test_other_account_and_soft_deleted_drive_reference_blocks(pg, api, drive):
    actor, client = api
    files, deleted, _ = drive
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
        other = user(True)
        db.add(Document(id=uuid4(), account_id=UUID(other.account_id), owner_user_id=UUID(other.id),
                        title="Other organization", content="", is_deleted=True, drive_file_id=vid.hex))
        db.commit()
    remote(files, vid)
    response = client.delete(f"/api/templates/{tid}/permanent")
    assert response.status_code == 409
    assert "Another DocsBee record" in response.json()["detail"]
    assert deleted == []


def test_disconnected_rate_limit_retry_and_conservative_404(pg, api, drive):
    actor, client = api
    files, deleted, failures = drive
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
    path = f"/api/templates/{tid}"
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["retrying"] == 1
        job = db.scalar(select(Job))
        assert job.last_error_code == "drive_disconnected"
        assert job.next_attempt_at > utc_now()
        assert job.started_at is None and job.attempts == 1
        assert queue.run_pending(db, dry_run=False)["due"] == 0
        connect(db, actor)
    remote(files, vid)
    failures["DELETE", vid.hex] = 429
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["retrying"] == 1
        job = db.scalar(select(Job))
        assert job.last_error_code == "drive_rate_limited"
        assert job.next_attempt_at - utc_now() > timedelta(minutes=9)
        assert job.started_at is not None and job.attempts == 2
    assert client.post(path + "/restore").status_code == 409
    del failures["DELETE", vid.hex]
    data = files.pop(vid.hex)
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["blocked"] == 1
        assert db.scalar(select(Job)).last_error_code == "drive_deletion_unconfirmed"
        assert db.get(LegalTemplate, tid) is not None
    assert deleted == []
    files[vid.hex] = data
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
    assert deleted == [vid.hex]


def test_missing_file_before_attempt_keeps_restoration_available(pg, api, drive):
    actor, client = api
    with Session(pg) as db:
        tid, _ = seed(db, actor, age=1, backed=(1,))
        connect(db, actor)
    path = f"/api/templates/{tid}"
    assert client.delete(path + "/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["blocked"] == 1
        assert db.scalar(select(Job)).last_error_code == "drive_file_unavailable"
    assert client.post(path + "/restore").status_code == 204


def test_revoked_token_can_be_retried_after_reconnect(pg, api, drive, monkeypatch):
    actor, client = api
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
        connect(db, actor)
    remote(drive[0], vid)
    path = f"/api/templates/{tid}/permanent"
    assert client.delete(path).status_code == 202
    def revoked(db, connection):
        raise HTTPException(401, "private credential error")
    with monkeypatch.context() as scoped:
        scoped.setattr(GoogleDriveService, "_access_token", revoked)
        with Session(pg) as db:
            assert queue.run_pending(db, dry_run=False)["retrying"] == 1
            job = db.scalar(select(Job))
            assert job.last_error_code == "drive_access_denied"
            assert job.started_at is None
    assert client.delete(path).status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1


def test_restart_resumes_durable_intent_after_worker_disappears(pg, api, drive):
    actor, client = api
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
        connect(db, actor)
    remote(drive[0], vid)
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 202
    with Session(pg) as db:
        job = db.scalar(select(Job))
        job.started_at = utc_now()
        job.status = "processing"
        job.drive_account_email = EMAIL
        db.commit()
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
    assert drive[1] == [vid.hex]


def test_receipt_survives_database_failure_and_worker_restart(pg, api, drive, monkeypatch):
    actor, client = api
    files, deleted, _ = drive
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
        connect(db, actor)
    remote(files, vid)
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 202
    acknowledge = queue.acknowledge_delete
    def fail_initial_receipt(db, job, at):
        monkeypatch.setattr(queue, "acknowledge_delete", acknowledge)
        raise OperationalError(None, None, RuntimeError("synthetic commit failure"))
    with monkeypatch.context() as scoped:
        scoped.setattr(TemplateTrashCleanup, "delete_rows", lambda *args: (_ for _ in ()).throw(
            OperationalError(None, None, RuntimeError("synthetic finalization failure"))))
        monkeypatch.setattr(queue, "acknowledge_delete", fail_initial_receipt)
        with Session(pg) as db:
            assert queue.run_pending(db, dry_run=False)["failed"] == 1
            assert db.get(LegalTemplate, tid) is not None
            job = db.scalar(select(Job))
            assert job.remote_deleted_at is not None
            assert job.last_error_code == "database_finalize_failed"
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 202
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
        assert db.get(LegalTemplate, tid) is None
    assert deleted == [vid.hex]


def test_30_day_dry_run_and_blocked_candidates_do_not_starve(pg, api, drive):
    actor, _ = api
    with Session(pg) as db:
        blocked, (protected,) = seed(db, actor, age=35)
        db.get(LegalTemplateVersion, protected).repository_content_path = "protected"
        db.commit()
        local, _ = seed(db, actor, age=33)
        drive_tid, (vid,) = seed(db, actor, age=32, backed=(1,))
        recent, _ = seed(db, actor, age=29)
        connect(db, actor)
        stats = TemplateTrashCleanup.run_expired(db, limit=1)
        assert (stats["retained"], stats["eligible"], stats["purged"]) == (1, 1, 0)
        assert db.get(LegalTemplate, local) is not None
        assert TemplateTrashCleanup.run_expired(db, dry_run=False, limit=1)["purged"] == 1
        assert TemplateTrashCleanup.run_expired(db, dry_run=False, limit=1)["queued"] == 1
        assert queue.run_pending(db)["due"] == 1
        assert db.get(LegalTemplate, drive_tid) is not None
        assert drive[1] == []
        remote(drive[0], vid)
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
        assert db.get(LegalTemplate, blocked) is not None
        assert db.get(LegalTemplate, recent) is not None


def test_pagination_and_expired_fallback(pg, api):
    actor, client = api
    with Session(pg) as db:
        for index in range(11):
            tid, (vid,) = seed(db, actor, age=index + 1)
        db.get(LegalTemplateVersion, vid).content_expired_at = utc_now()
        db.commit()
    first = client.get("/api/templates/trash").json()
    assert len(first["items"]) == 10 and first["pagination"]["total_pages"] == 2
    second = client.get("/api/templates/trash?page=2").json()
    assert len(second["items"]) == 1
    assert second["items"][0]["content_expired"] and not second["items"][0]["can_restore"]
    path = f"/api/templates/{tid}"
    assert client.post(path + "/restore").status_code == 410
    assert client.delete(path + "/permanent").status_code == 204
    second = client.get("/api/templates/trash?page=2").json()
    assert second["pagination"]["total_pages"] == 1 and second["items"] == []


def test_concurrent_backup_and_cleanup_use_the_same_parent_lock(pg, api, drive, monkeypatch):
    actor, client = api
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor)
        connect(db, actor)
    entered, release, deletion_started = Event(), Event(), Event()
    def upload(*args):
        entered.set()
        assert release.wait(5)
        return {"file_id": vid.hex, "sha256": SHA}
    def back_up():
        with Session(pg) as db:
            return backup.stage(db, LegalTemplateVersion, vid, UUID(actor.id), ("content_html",))
    def move_and_delete():
        deletion_started.set()
        path = f"/api/templates/{tid}"
        assert client.delete(path).status_code == 204
        return client.delete(path + "/permanent").status_code
    monkeypatch.setattr(backup.DriveContentStorage, "upload", upload)
    with ThreadPoolExecutor(2) as executor:
        backup_result = executor.submit(back_up)
        try:
            assert entered.wait(5)
            delete_result = executor.submit(move_and_delete)
            assert deletion_started.wait(5)
            assert not delete_result.done()
        finally:
            release.set()
        assert backup_result.result(timeout=5)
        assert delete_result.result(timeout=5) == 202
    remote(drive[0], vid)
    assert not back_up()
    with Session(pg) as db:
        assert queue.run_pending(db, dry_run=False)["finalized"] == 1
    assert not back_up()


def test_worker_claim_blocks_concurrent_worker_and_restore(pg, api, drive, monkeypatch):
    actor, client = api
    with Session(pg) as db:
        tid, (vid,) = seed(db, actor, age=1, backed=(1,))
        connect(db, actor)
    remote(drive[0], vid)
    assert client.delete(f"/api/templates/{tid}/permanent").status_code == 202
    entered, release = Event(), Event()
    real_delete = queue.delete_verified_file
    def pause(job, token):
        entered.set()
        assert release.wait(5)
        real_delete(job, token)
    monkeypatch.setattr(queue, "delete_verified_file", pause)
    def work():
        with Session(pg) as db:
            return queue.run_pending(db, dry_run=False)
    with ThreadPoolExecutor(2) as executor:
        process = executor.submit(work)
        try:
            assert entered.wait(5)
            assert work()["skipped"] == 1
            restore = executor.submit(client.post, f"/api/templates/{tid}/restore")
        finally:
            release.set()
        assert process.result(timeout=5)["remote_deleted"] == 1
        assert restore.result(timeout=5).status_code in (404, 409)
    assert drive[1] == [vid.hex]


def test_concurrent_version_creation_after_purge_uses_next_number(pg):
    actor = user(True)
    with Session(pg) as db:
        tid, (_, newest) = seed(db, actor, count=2)
        Management.set_version_deleted(db, actor, tid, newest, deleted=True)
        db.commit()
    with Session(pg) as purge:
        assert TemplateTrashCleanup.purge(purge, actor, tid, newest, dry_run=False)[0] == "purged"
        def create():
            with Session(pg) as db:
                version = LegalTemplateVersions.create_version(db, actor, tid, version_data())
                number = version.version_number
                db.commit()
                return number
        with ThreadPoolExecutor(2) as executor:
            versions = [executor.submit(create) for _ in range(2)]
            purge.commit()
            assert sorted(future.result(timeout=5) for future in versions) == [3, 4]
