from collections.abc import Generator
from fastapi import BackgroundTasks

from app.core.performance import install_db_timing
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.base import Base

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
)

install_db_timing(engine)

SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def get_db(background_tasks: BackgroundTasks = None) -> Generator[Session, None, None]:
    db = SessionLocal()
    if background_tasks is not None:
        from app.services.immediate_content_backup import dispatch
        jobs = set()
        db.info['immediate_content_backup'] = jobs
        background_tasks.add_task(dispatch, jobs)
    try:
        yield db
    finally:
        db.close()
