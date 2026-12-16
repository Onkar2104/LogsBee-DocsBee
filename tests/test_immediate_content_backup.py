from uuid import uuid4
from sqlalchemy.orm import Session
from app.models.document import Document
from app.services.immediate_content_backup import enqueue


def test_enqueue_deduplicates_request_jobs():
    with Session() as db:
        jobs = set()
        db.info["immediate_content_backup"] = jobs
        row_id = uuid4()
        enqueue(db, Document, row_id)
        enqueue(db, Document, row_id)
        assert jobs == {(Document, row_id)}


def test_enqueue_without_request_dispatcher_is_noop():
    with Session() as db:
        enqueue(db, Document, uuid4())
        assert "immediate_content_backup" not in db.info
