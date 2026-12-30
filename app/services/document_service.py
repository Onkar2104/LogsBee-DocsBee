from app.core.api_errors import FieldValidationError, CodedHTTPException, ErrorCode
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentShare
from app.models.document_format_version import DocumentFormatVersion
from app.models.google_drive import AudioRecording
from app.models.user_settings import UserSettings
from app.repositories.document_repository import DocumentRepository
from app.schemas.document import DocumentCreate, DocumentUpdate
from app.services.google_drive_service import GoogleDriveService
from app.services.legal_document_catalog import validate_document_metadata


class DocumentService:
    @staticmethod
    def _automatic_backup_enabled(db: Session, user_id: uuid.UUID) -> bool:
        row = db.query(UserSettings).filter(UserSettings.user_id == user_id).first()
        return row.automatic_backup_enabled if row else True

    @staticmethod
    def _is_admin(user) -> bool:
        return bool(user.role and getattr(user.role, "is_system_role", False) is True and user.role.name.strip().lower() == "admin")

    @staticmethod
    def _require_account(user) -> uuid.UUID:
        if (not user.account_id or not user.account or user.account.id != user.account_id
                or not user.account.is_active or user.account.is_deleted):
            raise HTTPException(status_code=403, detail="Active organization membership is required.")
        return uuid.UUID(user.account_id)

    @classmethod
    def _can_manage(cls, document: Document, user) -> bool:
        return document.owner_user_id == uuid.UUID(user.id) or cls._is_admin(user)

    @classmethod
    def _get_visible_document(cls, db: Session, document_id: uuid.UUID, user) -> Document:
        account_id = cls._require_account(user)
        document = DocumentRepository.get_active_by_id(db, document_id)
        if document is None or document.account_id != account_id:
            raise HTTPException(status_code=404, detail="Document not found.")
        if cls._can_manage(document, user):
            return document
        share = DocumentRepository.get_share(db, document.id, uuid.UUID(user.id))
        if share is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return document

    @classmethod
    def create(cls, db: Session, data: DocumentCreate, user):
        account_id = cls._require_account(user)
        document_id = uuid.uuid4()
        title = data.title.strip()
        try:
            legal_metadata = validate_document_metadata(
                data.formatting_mode, data.jurisdiction, data.legal_category, data.document_type
            )
        except ValueError as exc:
            raise FieldValidationError(["body", "document_type"], "metadata_invalid") from exc
        from app.services.document_association_service import DocumentAssociationService
        DocumentAssociationService.validate(db, user, data.client_id, data.case_id)
        if data.create_case:
            from app.services.client_service import ClientService
            if not data.client_id or data.case_id or legal_metadata["formatting_mode"] != "legal":
                raise FieldValidationError(["body", "create_case"], "create_case_invalid")
            for permission in ("cases.create", "cases.view"):
                ClientService.get_visible(db, user, data.client_id, permission)
        # Persist first; the scheduled backup worker processes pending content.
        DocumentAssociationService.validate(db, user, data.client_id, data.case_id, lock=True)
        case_id = data.case_id
        if data.create_case:
            from app.services.client_service import ClientService
            from app.models.client import ClientCase, CaseAssignment
            from app.schemas.case import CaseCreate
            _, user_id, admin = ClientService.require_permission(user, "cases.create")
            ClientService.get_visible(db, user, data.client_id, "cases.create", lock=True)
            ClientService.require_permission(user, "cases.view")
            case_data = CaseCreate(case_title=title, legal_category=legal_metadata["legal_category"], case_type=legal_metadata["document_type"])
            case = ClientCase(id=uuid.uuid4(), account_id=account_id, client_id=data.client_id, created_by=user_id, **case_data.model_dump())
            db.add(case)
            db.flush()
            if not admin:
                db.add(CaseAssignment(account_id=account_id, client_id=data.client_id, case_id=case.id, user_id=user_id, assigned_by=user_id))
            case_id = case.id
        document = Document(
            id=document_id,
            client_id=data.client_id,
            case_id=case_id,
            title=title,
            content=data.content,
            **legal_metadata,
            owner_user_id=uuid.UUID(user.id),
            account_id=account_id,
            backup_status="not_backed_up",
        )
        try:
            db.add(document)
            db.commit()
            db.refresh(document)
            from app.services.immediate_content_backup import enqueue
            enqueue(db, Document, document.id)
            return cls._with_content(db, document)
        except Exception:
            db.rollback()
            raise

    @classmethod
    def list_for_user(cls, db: Session, user, access_token: str, scope: str = "my", page: int = 1, page_size: int = 10, search: str | None = None, legal_category: str | None = None, document_type: str | None = None, case_id: uuid.UUID | None = None):
        account_id = cls._require_account(user)
        current_user_id = uuid.UUID(user.id)

        query = db.query(Document).filter(
            Document.account_id == account_id,
            Document.is_deleted.is_(False),
        )
        if scope == "my":
            query = query.filter(Document.owner_user_id == current_user_id)
        elif scope == "shared":
            query = (
                query.join(DocumentShare, DocumentShare.document_id == Document.id)
                .filter(DocumentShare.shared_with_user_id == current_user_id)
            )
        elif scope == "shared_by_me":
            query = (
                query.join(DocumentShare, DocumentShare.document_id == Document.id)
                .filter(DocumentShare.shared_by_user_id == current_user_id)
                .distinct()
            )
        else:
            raise HTTPException(status_code=400, detail="Scope must be 'my', 'shared', or 'shared_by_me'.")

        from app.services.client_service import ClientService
        from app.services.document_association_service import DocumentAssociationService
        from app.models.client import Client, ClientCase, ClientAssignment, CaseAssignment
        from sqlalchemy import exists, or_

        def visible_cases(identifiers):
            if not identifiers:
                return {}
            try:
                _, _, admin = ClientService.require_permission(user, "cases.view")
                ClientService.require_permission(user, "clients.view")
            except HTTPException as exc:
                if exc.status_code in (403, 404):
                    return {}
                raise
            cases = db.query(ClientCase, Client).join(
                Client, Client.id == ClientCase.client_id
            ).filter(
                ClientCase.account_id == account_id,
                Client.account_id == account_id,
                ClientCase.id.in_(identifiers),
            )
            if not admin:
                cases = cases.filter(or_(
                    exists().where(
                        ClientAssignment.account_id == account_id,
                        ClientAssignment.client_id == ClientCase.client_id,
                        ClientAssignment.user_id == current_user_id,
                    ),
                    exists().where(
                        CaseAssignment.account_id == account_id,
                        CaseAssignment.client_id == ClientCase.client_id,
                        CaseAssignment.case_id == ClientCase.id,
                        CaseAssignment.user_id == current_user_id,
                    ),
                ))
            return {
                case.id: {"case_id": case.id, "case_title": case.case_title,
                          "client_id": client.id,
                          "client_name": f"{client.first_name} {client.last_name}".strip()}
                for case, client in cases.all()
            }

        case_cache = {}
        if case_id is not None:
            case_cache = visible_cases({case_id})
            if case_id not in case_cache:
                raise HTTPException(404, "Case not found.")
            query = query.filter(Document.case_id == case_id)

        # Build filter choices from the complete scope before applying active filters.
        filter_rows = query.with_entities(Document.legal_category, Document.document_type).distinct().all()
        available_filters = {
            "legal_categories": sorted({row[0] for row in filter_rows if row[0]}),
            "document_types": sorted({row[1] for row in filter_rows if row[1]}),
        }

        if search and search.strip():
            term = search.strip()
            query = query.filter(
                Document.title.ilike(f"%{term}%")
                | Document.content.ilike(f"%{term}%")
            )
        if legal_category:
            query = query.filter(Document.legal_category == legal_category)
        if document_type:
            query = query.filter(Document.document_type == document_type)

        total_records = query.order_by(None).count()
        documents = (
            query.order_by(Document.updated_at.desc(), Document.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        from app.integrations.logsbee.client import logsbee_client
        document_ids = [document.id for document in documents]
        case_cache.update(visible_cases({
            document.case_id for document in documents
            if document.case_id is not None and document.case_id not in case_cache
        }))
        pending_audio_ids = set()
        shares = {}
        if document_ids:
            pending_audio_ids = {
                row[0] for row in db.query(AudioRecording.document_id).filter(
                    AudioRecording.document_id.in_(document_ids),
                    AudioRecording.backup_status != "backed_up",
                ).distinct().all()
            }
            if scope == "shared":
                shares = {
                    share.document_id: share for share in db.query(DocumentShare).filter(
                        DocumentShare.document_id.in_(document_ids),
                        DocumentShare.shared_with_user_id == current_user_id,
                    ).all()
                }
        results = []
        member_cache = {}
        from app.services.content_storage_status import storage_fields
        for document in documents:
            item = {
                **storage_fields(document),
                "id": document.id,
                "title": document.title,
                "content": document.content,
                "formatting_mode": document.formatting_mode,
                "jurisdiction": document.jurisdiction,
                "legal_category": document.legal_category,
                "document_type": document.document_type,
                "backup_status": document.backup_status,
                "drive_web_view_link": document.drive_web_view_link,
                "audio_backup_status": "not_backed_up" if document.id in pending_audio_ids else "backed_up",
                "owner_user_id": document.owner_user_id,
                "account_id": document.account_id,
                "created_at": document.created_at,
                "updated_at": document.updated_at,
                "updated_by": document.updated_by,
                "shared_by_user_id": None,
                "shared_by_name": None,
            }
            item.update({"source_type": document.source_type,
                         "is_primary_case_document": document.is_primary_case_document,
                         "document_language": document.document_language,
                         "can_delete": DocumentAssociationService.can_manage(document, user) and not document.is_primary_case_document})
            if document.case_id is not None:
                item.update(case_cache.get(document.case_id) or {})
            if scope == "shared":
                share = shares.get(document.id)
                if share:
                    item["shared_by_user_id"] = share.shared_by_user_id
                    sender_id = str(share.shared_by_user_id)
                    if sender_id not in member_cache:
                        member_cache[sender_id] = logsbee_client.get_member_summary(
                            access_token, share.shared_by_user_id
                        )
                    member = member_cache[sender_id]
                    if member:
                        item["shared_by_name"] = " ".join(
                            part for part in [member.get("first_name"), member.get("last_name")] if part
                        ) or member.get("email")
            results.append(item)
        total_pages = (total_records + page_size - 1) // page_size
        return {
            "items": results,
            "filters": available_filters,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total_records": total_records,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_previous": page > 1,
            },
        }


    @classmethod
    def get_sharing_summary(cls, db: Session, user):
        account_id = cls._require_account(user)
        current_user_id = uuid.UUID(user.id)
        shared_by_me_count = (
            db.query(Document.id)
            .join(DocumentShare, DocumentShare.document_id == Document.id)
            .filter(
                Document.account_id == account_id,
                Document.is_deleted.is_(False),
                DocumentShare.shared_by_user_id == current_user_id,
            )
            .distinct()
            .count()
        )
        return {"shared_by_me_count": shared_by_me_count}

    @staticmethod
    def _backup_canonical_content(db: Session, document: Document) -> bool:
        from app.services.drive_content_storage import DriveContentStorage
        if document.content_expired_at is not None:
            return False
        document_id = document.id
        snapshot = document.content
        values_snapshot = document.template_values_snapshot
        owner_id = document.owner_user_id
        fallback_age = document.fallback_created_at
        if fallback_age is None:
            return bool(document.canonical_drive_file_id and document.canonical_content_sha256)
        try:
            remote = DriveContentStorage.upload(
                db, document.owner_user_id, document_id,
                {"schema_version": 1, "content": snapshot, "template_values_snapshot": values_snapshot},
            )
        except HTTPException:
            return False
        document = db.query(Document).filter(Document.id == document_id, Document.is_deleted.is_(False)).populate_existing().with_for_update().one_or_none()
        if (document is None or document.content_expired_at is not None
                or document.owner_user_id != owner_id or document.fallback_created_at != fallback_age
                or document.content != snapshot or document.template_values_snapshot != values_snapshot):
            db.rollback()
            return False
        document.canonical_drive_file_id = remote["file_id"]
        document.canonical_content_sha256 = remote["sha256"]
        db.commit()
        return True

    @classmethod
    def _with_content(cls, db: Session, document: Document) -> Document:
        if document.content_expired_at is not None:
            raise CodedHTTPException(410, "Document content expired after 15 days without backup.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
        # Database content is canonical. Fetch from Drive only for legacy records
        # created before database fallback storage was introduced.
        if document.canonical_drive_file_id and document.canonical_content_sha256 and document.fallback_created_at is None:
            from app.services.drive_content_storage import DriveContentStorage
            from sqlalchemy.orm.attributes import set_committed_value
            payload = DriveContentStorage.download(
                db, document.owner_user_id, document.canonical_drive_file_id,
                document.canonical_content_sha256,
            )
            if not isinstance(payload, dict) or not isinstance(payload.get("content"), str):
                raise HTTPException(502, "Invalid canonical document content.")
            set_committed_value(document, "content", payload["content"])
            if "template_values_snapshot" in payload:
                snapshot = payload["template_values_snapshot"]
                if snapshot is not None and not isinstance(snapshot, str):
                    raise HTTPException(502, "Invalid canonical document field snapshot.")
                set_committed_value(document, "template_values_snapshot", snapshot)
        elif not document.content and document.drive_file_id and document.backup_status == "backed_up" and not document.canonical_drive_file_id and document.fallback_created_at is None:
            try:
                document.content = GoogleDriveService.download_document(
                    db, str(document.owner_user_id), document.drive_file_id
                )
                # Backfill legacy Drive-only documents into the database once.
                db.commit()
            except HTTPException:
                if not document.content:
                    raise
        pending_audio = db.query(AudioRecording.id).filter(
            AudioRecording.document_id == document.id,
            AudioRecording.backup_status != "backed_up",
        ).count()
        document.audio_backup_status = "not_backed_up" if pending_audio else "backed_up"
        return document

    @classmethod
    def backup(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the owner or Account Admin can back up this document.")
        if document.content_expired_at is not None:
            raise CodedHTTPException(410, "Document content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
        if document.backup_status != "backed_up":
            # Hydrate legacy Drive-only records before attempting an update.
            original_content = cls._with_content(db, document).content
            try:
                if document.drive_file_id:
                    remote = GoogleDriveService.update_drive_document(
                        db, str(document.owner_user_id), document.drive_file_id, document.title, original_content
                    )
                else:
                    remote = GoogleDriveService.upload_document(
                        db, str(document.owner_user_id), str(document.id), document.title, original_content
                    )
            except HTTPException as exc:
                # Preserve the actionable Google Drive failure (for example,
                # reconnect-required, token refresh, permission, or upload error)
                # instead of replacing every failure with the same generic message.
                raise HTTPException(
                    status_code=502,
                    detail=f"Google Drive backup failed: {exc.detail} Your document remains safely stored in DocsBee.",
                ) from exc
            if not remote:
                raise CodedHTTPException(status_code=409, detail="Connect Google Drive to back up this document.", code=ErrorCode.DRIVE_NOT_CONNECTED)
            document.drive_file_id = remote["id"]
            document.drive_web_view_link = remote.get("webViewLink") or document.drive_web_view_link
            document.content = original_content
            document.backup_status = "backed_up"
            document.last_backup_at = datetime.now(timezone.utc)
            db.commit()
        if not document.canonical_content_sha256:
            cls._backup_canonical_content(db, document)
        audio_items = db.query(AudioRecording).filter(
            AudioRecording.document_id == document.id,
            AudioRecording.is_deleted.is_(False),
            AudioRecording.file_data.isnot(None),
            AudioRecording.backup_status != "backed_up",
        ).all()
        audio_backed_up = 0
        for audio in audio_items:
            try:
                saved = GoogleDriveService.upload_recording(
                    db=db, user_id=str(audio.user_id), audio=audio.file_data or b"",
                    filename=audio.file_name, mime_type=audio.mime_type,
                    duration=audio.duration_seconds, language=audio.language,
                    transcript=audio.transcript, document_id=document.id, recording_id=audio.id,
                )
                if saved:
                    audio_backed_up += 1
            except HTTPException:
                db.rollback()
        audio_pending = db.query(AudioRecording).filter(
            AudioRecording.document_id == document.id,
            AudioRecording.backup_status != "backed_up",
        ).count()
        return {"backed_up": audio_pending == 0, "backup_status": document.backup_status, "audio_backup_status": "not_backed_up" if audio_pending else "backed_up", "audio_backed_up": audio_backed_up, "audio_pending": audio_pending}

    @classmethod
    def get(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_visible_document(db, document_id, user)
        return cls._with_content(db, document)

    @classmethod
    def update(cls, db: Session, document_id: uuid.UUID, data: DocumentUpdate, user):
        account_id = cls._require_account(user)
        document = db.query(Document).filter(Document.id == document_id, Document.account_id == account_id, Document.is_deleted.is_(False)).populate_existing().with_for_update().one_or_none()
        if document is None:
            raise HTTPException(404, "Document not found.")
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            share = DocumentRepository.get_share(db, document.id, uuid.UUID(user.id))
            if share is None or share.edit_request_status != "approved":
                raise HTTPException(status_code=403, detail="Edit access has not been approved.")
        if document.content_expired_at is not None:
            raise CodedHTTPException(410, "Document content has expired.", code=ErrorCode.DOCUMENT_CONTENT_EXPIRED)
        changes = data.model_dump(exclude_unset=True)
        metadata_fields = {"formatting_mode", "jurisdiction", "legal_category", "document_type"}
        if document.source_type == "template" and any(key in changes and changes[key] != getattr(document, key) for key in metadata_fields):
            raise HTTPException(409, "Template legal classification is fixed.")
        if metadata_fields.intersection(changes):
            candidate = {
                "formatting_mode": changes.get("formatting_mode", document.formatting_mode),
                "jurisdiction": changes.get("jurisdiction", document.jurisdiction),
                "legal_category": changes.get("legal_category", document.legal_category),
                "document_type": changes.get("document_type", document.document_type),
            }
            try:
                changes.update(validate_document_metadata(
                    candidate["formatting_mode"], candidate["jurisdiction"],
                    candidate["legal_category"], candidate["document_type"],
                ))
            except ValueError as exc:
                raise FieldValidationError(["body", "document_type"], "metadata_invalid") from exc
        title = changes.get("title", document.title)
        content = changes.get("content")
        was_external = document.fallback_created_at is None
        if was_external or content is None:
            cls._with_content(db, document)
        if content is None:
            content = document.content
        for key in metadata_fields.intersection(changes):
            setattr(document, key, changes[key])
        document.title = title
        if document.content != content or document.fallback_created_at is None:
            document.canonical_content_sha256 = None
            if document.fallback_created_at is None:
                document.fallback_created_at = datetime.now(timezone.utc)
        document.content = content
        if was_external:
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(document, "content")
            flag_modified(document, "template_values_snapshot")
        document.backup_status = "not_backed_up"
        document.updated_by = uuid.UUID(user.id)
        document.updated_at = datetime.now(timezone.utc)

        # Commit the canonical DocsBee copy before attempting Google Drive.
        # Network failures must not prevent the user's document edits from saving.
        DocumentRepository.commit(db)
        db.refresh(document)

        from app.services.immediate_content_backup import enqueue
        enqueue(db, Document, document.id)
        # Pending rows are durable across process restarts and retried by run_backup.
        return cls._with_content(db, document)

    @classmethod
    def _get_account_document(cls, db: Session, document_id: uuid.UUID, user, include_deleted: bool = False, *, lock: bool = False):
        account_id = cls._require_account(user)
        query = db.query(Document).filter(Document.id == document_id, Document.account_id == account_id)
        if not include_deleted:
            query = query.filter(Document.is_deleted.is_(False))
        if lock:
            query = query.populate_existing().with_for_update()
        document = query.first()
        if document is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the document owner or Account Admin can manage this document.")
        return document

    @classmethod
    def _delete_document_drive_backups(cls, db: Session, document: Document) -> list[str]:
        """Delete linked Drive files under the caller's parent lock; caller commits."""
        failures = []
        versions = db.query(DocumentFormatVersion).filter(
            DocumentFormatVersion.document_id == document.id
        ).order_by(DocumentFormatVersion.id).populate_existing().with_for_update().all()
        recordings = db.query(AudioRecording).filter(AudioRecording.document_id == document.id).order_by(AudioRecording.id).populate_existing().with_for_update().all()
        targets = [(row, field) for row in [document, *versions]
                   for field in ("drive_file_id", "canonical_drive_file_id")]
        targets.extend((recording, field) for recording in recordings
                       for field in ("drive_file_id", "transcript_drive_file_id"))
        for row, field in targets:
            file_id = getattr(row, field)
            if not file_id:
                continue
            owner_id = str(document.owner_user_id) if row is document or isinstance(row, DocumentFormatVersion) else str(row.user_id)
            try:
                GoogleDriveService.delete_drive_file(db, owner_id, file_id)
                setattr(row, field, None)
                if field == "canonical_drive_file_id":
                    row.canonical_content_sha256 = None
                elif field == "transcript_drive_file_id":
                    row.transcript_sha256 = None
                elif hasattr(row, "drive_web_view_link"):
                    row.drive_web_view_link = None
                if field != "transcript_drive_file_id" and hasattr(row, "backup_status"):
                    row.backup_status = "not_backed_up"
            except HTTPException:
                failures.append(file_id)
        return failures

    @classmethod
    def delete(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user)
        if document.is_primary_case_document:
            raise HTTPException(409, "Primary case documents cannot be moved to Trash.")
        document.is_deleted = True
        document.deleted_at = datetime.now(timezone.utc)
        document.deleted_by = uuid.UUID(user.id)
        db.commit()
        return {"message": "Document moved to Trash.", "restore_days": 30}

    @classmethod
    def list_trash(cls, db: Session, user, page: int = 1, page_size: int = 10):
        account_id = cls._require_account(user)
        query = db.query(Document).filter(Document.account_id == account_id, Document.is_deleted.is_(True))
        if not cls._is_admin(user):
            query = query.filter(Document.owner_user_id == uuid.UUID(user.id))
        total = query.count()
        items = query.order_by(Document.deleted_at.desc(), Document.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
        pages = (total + page_size - 1) // page_size
        return {
            "items": [{
                "id": item.id, "title": item.title, "owner_user_id": item.owner_user_id,
                "deleted_at": item.deleted_at, "deleted_by": item.deleted_by,
                "drive_cleanup_pending": False,
                "expires_at": item.deleted_at + __import__("datetime").timedelta(days=30) if item.deleted_at else None,
                "days_remaining": max(0, 30 - ((datetime.now(timezone.utc) - (item.deleted_at.replace(tzinfo=timezone.utc) if item.deleted_at and item.deleted_at.tzinfo is None else item.deleted_at)).days)) if item.deleted_at else 30,
                "created_at": item.created_at, "updated_at": item.updated_at,
            } for item in items],
            "pagination": {
                "page": page, "page_size": page_size, "total_records": total,
                "total_pages": pages, "has_next": page < pages, "has_previous": page > 1,
            },
        }

    @classmethod
    def restore_document(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user, include_deleted=True, lock=True)
        if not document.is_deleted:
            raise HTTPException(status_code=409, detail="Document is not in Trash.")
        deleted_at = document.deleted_at.replace(tzinfo=timezone.utc) if document.deleted_at and document.deleted_at.tzinfo is None else document.deleted_at
        if not document.is_primary_case_document and deleted_at and deleted_at + __import__("datetime").timedelta(days=30) <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="The 30-day restore period has expired.")
        document.is_deleted = False
        document.deleted_at = None
        document.deleted_by = None
        document.backup_status = "not_backed_up" if not document.drive_file_id else document.backup_status
        db.commit()
        return {"message": "Document restored successfully.", "id": document.id}

    @classmethod
    def permanently_delete_document(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user, include_deleted=True, lock=True)
        if not document.is_deleted:
            raise HTTPException(status_code=409, detail="Move the document to Trash before permanently deleting it.")
        if document.is_primary_case_document:
            raise HTTPException(409, "Primary case documents cannot be permanently deleted.")
        failures = cls._delete_document_drive_backups(db, document)
        if failures:
            db.commit()  # Persist completed remote deletions for a later retry.
            raise HTTPException(status_code=502, detail=f"{len(failures)} Google Drive backup(s) could not be deleted. Retry permanent deletion after reconnecting Google Drive.")
        db.query(AudioRecording).filter(AudioRecording.document_id == document.id).delete(synchronize_session=False)
        document.active_format_version_id = None
        db.flush()
        db.delete(document)
        db.commit()
        return {"message": "Document permanently deleted."}

    @classmethod
    def list_deleted_versions(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user, include_deleted=True)
        versions = db.query(DocumentFormatVersion).filter(
            DocumentFormatVersion.document_id == document.id,
            DocumentFormatVersion.is_deleted.is_(True),
        ).order_by(DocumentFormatVersion.deleted_at.desc()).all()
        return {"items": [{
            "id": item.id, "version_number": item.version_number,
            "deleted_at": item.deleted_at, "created_at": item.created_at,
        } for item in versions]}

    @classmethod
    def delete_version(cls, db: Session, document_id: uuid.UUID, version_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user)
        version = db.query(DocumentFormatVersion).filter(
            DocumentFormatVersion.id == version_id,
            DocumentFormatVersion.document_id == document.id,
            DocumentFormatVersion.is_deleted.is_(False),
        ).first()
        if version is None:
            raise HTTPException(status_code=404, detail="Formatted version not found.")
        was_active = document.active_format_version_id == version.id
        version.is_deleted = True
        version.deleted_at = datetime.now(timezone.utc)
        version.deleted_by = uuid.UUID(user.id)
        if was_active:
            replacement = db.query(DocumentFormatVersion).filter(
                DocumentFormatVersion.document_id == document.id,
                DocumentFormatVersion.is_deleted.is_(False),
                DocumentFormatVersion.id != version.id,
                DocumentFormatVersion.content_expired_at.is_(None),
            ).order_by(DocumentFormatVersion.version_number.desc()).first()
            document.active_format_version_id = replacement.id if replacement else None
        db.commit()
        return {"message": "Formatted version moved to Trash.", "active_version_id": document.active_format_version_id}

    @classmethod
    def restore_version(cls, db: Session, document_id: uuid.UUID, version_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user, lock=True)
        version = db.query(DocumentFormatVersion).filter(
            DocumentFormatVersion.id == version_id,
            DocumentFormatVersion.document_id == document.id,
            DocumentFormatVersion.is_deleted.is_(True),
        ).populate_existing().with_for_update().first()
        if version is None:
            raise HTTPException(status_code=404, detail="Deleted formatted version not found.")
        deleted_at = version.deleted_at.replace(tzinfo=timezone.utc) if version.deleted_at and version.deleted_at.tzinfo is None else version.deleted_at
        if deleted_at and deleted_at + __import__("datetime").timedelta(days=30) <= datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="The 30-day restore period has expired.")
        version.is_deleted = False
        version.deleted_at = None
        version.deleted_by = None
        version.backup_status = "not_backed_up" if not version.drive_file_id else version.backup_status
        db.commit()
        return {"message": "Formatted version restored.", "id": version.id}

    @classmethod
    def permanently_delete_version(cls, db: Session, document_id: uuid.UUID, version_id: uuid.UUID, user):
        document = cls._get_account_document(db, document_id, user, lock=True)
        version = db.query(DocumentFormatVersion).filter(
            DocumentFormatVersion.id == version_id,
            DocumentFormatVersion.document_id == document.id,
            DocumentFormatVersion.is_deleted.is_(True),
        ).populate_existing().with_for_update().first()
        if version is None:
            raise HTTPException(status_code=404, detail="Deleted formatted version not found.")
        for file_id in set(filter(None, (version.drive_file_id, version.canonical_drive_file_id))):
            GoogleDriveService.delete_drive_file(db, str(document.owner_user_id), file_id)
        db.delete(version)
        db.commit()
        return {"message": "Formatted version permanently deleted."}


    @classmethod
    def list_all_deleted_versions(cls, db: Session, user):
        account_id = cls._require_account(user)
        query = db.query(DocumentFormatVersion, Document).join(
            Document, Document.id == DocumentFormatVersion.document_id
        ).filter(
            Document.account_id == account_id,
            DocumentFormatVersion.is_deleted.is_(True),
            Document.is_deleted.is_(False),
        )
        if not cls._is_admin(user):
            query = query.filter(Document.owner_user_id == uuid.UUID(user.id))
        rows = query.order_by(DocumentFormatVersion.deleted_at.desc()).limit(500).all()
        now = datetime.now(timezone.utc)
        items = []
        for version, document in rows:
            deleted_at = version.deleted_at.replace(tzinfo=timezone.utc) if version.deleted_at and version.deleted_at.tzinfo is None else version.deleted_at
            days = max(0, 30 - (now - deleted_at).days) if deleted_at else 30
            items.append({
                "id": version.id, "document_id": document.id, "document_title": document.title,
                "version_number": version.version_number, "deleted_at": version.deleted_at,
                "expires_at": deleted_at + __import__("datetime").timedelta(days=30) if deleted_at else None,
                "days_remaining": days, "drive_cleanup_pending": bool(version.drive_file_id),
            })
        return {"items": items}

    @classmethod
    def purge_expired_trash(cls, db: Session, *, dry_run: bool = True, now=None) -> dict:
        """Preview expired Trash by default; apply only with all three CRON gates."""
        from app.core.config import settings
        from datetime import timedelta

        if not dry_run and not (settings.cron_enabled and settings.cron_trash_cleanup_enabled
                                and settings.trash_cleanup_apply_enabled):
            raise RuntimeError("Permanent scheduled Trash cleanup is disabled.")
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=30)
        documents = db.query(Document).filter(
            Document.is_deleted.is_(True), Document.deleted_at <= cutoff,
            Document.is_primary_case_document.is_(False)
        )
        versions = db.query(DocumentFormatVersion).join(
            Document, Document.id == DocumentFormatVersion.document_id
        ).filter(
            DocumentFormatVersion.is_deleted.is_(True),
            DocumentFormatVersion.deleted_at <= cutoff,
            Document.is_deleted.is_(False),
        )
        audio = db.query(AudioRecording).filter(
            AudioRecording.is_deleted.is_(True), AudioRecording.deleted_at <= cutoff
        )
        # Do not purge audio independently when its parent is an expired Trash
        # candidate. If parent cleanup is skipped or fails, leave its children
        # for a later parent cleanup, matching the dry-run inventory.
        from sqlalchemy import or_
        parent_ids = documents.with_entities(Document.id)
        audio = audio.filter(or_(
            AudioRecording.document_id.is_(None),
            AudioRecording.document_id.not_in(parent_ids)
        ))
        if dry_run:
            linked_versions = db.query(DocumentFormatVersion).filter(
                DocumentFormatVersion.document_id.in_(parent_ids)).count()
            linked_audio = db.query(AudioRecording).filter(
                AudioRecording.document_id.in_(parent_ids)).count()
            standalone_audio = audio.count()
            return {"dry_run": True, "retention_days": 30,
                    "candidates": {"documents": documents.count(),
                                   "versions": versions.count(),
                                   "audio": standalone_audio,
                                   "linked_versions": linked_versions,
                                   "linked_audio": linked_audio}}

        deleted_documents = deleted_audio = deleted_versions = failed = skipped = 0
        # Snapshot IDs, then recheck eligibility while locking each row. Lock
        # parents before versions; never hold a stale object across a commit.
        for (document_id,) in documents.with_entities(Document.id).all():
            document = documents.filter(Document.id == document_id).populate_existing().with_for_update(skip_locked=True).first()
            if document is None:
                skipped += 1
                db.rollback()
                continue
            # Check child locks before contacting Drive. NOWAIT avoids a long
            # wait (or a partial remote purge) during an in-flight child edit.
            from sqlalchemy.exc import DBAPIError
            try:
                db.query(DocumentFormatVersion.id).filter(
                    DocumentFormatVersion.document_id == document_id
                ).order_by(DocumentFormatVersion.id).with_for_update(nowait=True).all()
                db.query(AudioRecording.id).filter(
                    AudioRecording.document_id == document_id
                ).order_by(AudioRecording.id).with_for_update(nowait=True).all()
            except DBAPIError as exc:
                db.rollback()
                if getattr(exc.orig, "sqlstate", None) != "55P03":
                    raise
                skipped += 1
                continue
            failures = cls._delete_document_drive_backups(db, document)
            if failures:
                failed += 1
                db.commit()  # Preserve successful remote deletions, keep the row.
                continue
            db.query(AudioRecording).filter(AudioRecording.document_id == document.id).delete(synchronize_session=False)
            document.active_format_version_id = None
            db.flush()
            db.delete(document)
            db.commit()
            deleted_documents += 1

        for version_id, document_id in versions.with_entities(DocumentFormatVersion.id, DocumentFormatVersion.document_id).all():
            document = db.query(Document).filter(
                Document.id == document_id, Document.is_deleted.is_(False)
            ).populate_existing().with_for_update(skip_locked=True).first()
            if document is None:
                skipped += 1
                db.rollback()
                continue
            version = versions.filter(DocumentFormatVersion.id == version_id).populate_existing().with_for_update(of=DocumentFormatVersion, skip_locked=True).first()
            if version is None:
                skipped += 1
                db.rollback()
                continue
            try:
                for file_id in set(filter(None, (version.drive_file_id, version.canonical_drive_file_id))):
                    GoogleDriveService.delete_drive_file(db, str(document.owner_user_id), file_id)
            except HTTPException:
                failed += 1
                db.rollback()
                continue
            db.delete(version)
            db.commit()
            deleted_versions += 1

        for (audio_id,) in audio.with_entities(AudioRecording.id).all():
            item = audio.filter(AudioRecording.id == audio_id).populate_existing().with_for_update(skip_locked=True).first()
            if item is None:
                skipped += 1
                db.rollback()
                continue
            try:
                for file_id in set(filter(None, (item.drive_file_id, item.transcript_drive_file_id))):
                    GoogleDriveService.delete_drive_file(db, str(item.user_id), file_id)
            except HTTPException:
                failed += 1
                db.rollback()
                continue
            db.delete(item)
            db.commit()
            deleted_audio += 1
        return {"dry_run": False, "retention_days": 30,
                "documents": deleted_documents, "audio": deleted_audio, "versions": deleted_versions,
                "failed": failed, "skipped": skipped}

    @classmethod
    def share(cls, db: Session, document_id: uuid.UUID, target_user_id: uuid.UUID, user, access_token: str):
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the owner or Account Admin can share this document.")
        if target_user_id == document.owner_user_id:
            raise HTTPException(status_code=400, detail="The document owner already has access.")
        from app.integrations.logsbee.client import logsbee_client
        logsbee_client.verify_same_account_member(access_token, target_user_id)
        existing = DocumentRepository.get_share(db, document.id, target_user_id)
        if existing:
            raise HTTPException(status_code=409, detail="Document is already shared with this user.")
        share = DocumentShare(
            document_id=document.id,
            shared_with_user_id=target_user_id,
            shared_by_user_id=uuid.UUID(user.id),
        )
        try:
            return DocumentRepository.create_share(db, share)
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail="Document is already shared with this user.")

    @classmethod
    def request_edit(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_visible_document(db, document_id, user)
        share = DocumentRepository.get_share(db, document.id, uuid.UUID(user.id))
        if share is None:
            raise HTTPException(status_code=403, detail="Only a shared user can request edit access.")
        if share.edit_request_status == "approved":
            raise HTTPException(status_code=409, detail="Edit access is already approved.")
        if share.edit_request_status == "pending":
            raise HTTPException(status_code=409, detail="An edit request is already pending.")
        share.edit_request_status = "pending"
        DocumentRepository.commit(db)
        db.refresh(share)
        return share

    @classmethod
    def decide_edit_request(cls, db: Session, document_id: uuid.UUID, target_user_id: uuid.UUID, decision: str, user):
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the owner or Account Admin can review edit requests.")
        share = DocumentRepository.get_share(db, document.id, target_user_id)
        if share is None or share.edit_request_status != "pending":
            raise HTTPException(status_code=404, detail="Pending edit request not found.")
        share.edit_request_status = decision
        share.edit_approved_by = uuid.UUID(user.id) if decision == "approved" else None
        share.edit_approved_at = datetime.now(timezone.utc) if decision == "approved" else None
        DocumentRepository.commit(db)
        db.refresh(share)
        return share

    @classmethod
    def list_shares(cls, db: Session, document_id: uuid.UUID, user):
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the owner or Account Admin can view sharing settings.")
        return DocumentRepository.list_shares(db, document.id)

    @classmethod
    def revoke_share(cls, db: Session, document_id: uuid.UUID, target_user_id: uuid.UUID, user):
        document = cls._get_visible_document(db, document_id, user)
        if not cls._can_manage(document, user):
            raise HTTPException(status_code=403, detail="Only the owner or Account Admin can revoke sharing.")
        share = DocumentRepository.get_share(db, document.id, target_user_id)
        if share is None:
            raise HTTPException(status_code=404, detail="Document share not found.")
        DocumentRepository.delete_share(db, share)
        return {"message": "Document access revoked successfully."}
