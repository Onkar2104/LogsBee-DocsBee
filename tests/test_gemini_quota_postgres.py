from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.models import gemini_call_state
from app.services.case_template_analysis import CaseTemplateAnalysis
from app.services.gemini_quota import Cooldown, PROJECT_TARGET, PostgresGeminiQuota

PRIMARY = "gemini-3.8-flash"
FALLBACK = "gemini-3.6-flash"


@pytest.fixture
def engines():
    url = os.getenv("VOICEDOCS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set VOICEDOCS_TEST_DATABASE_URL for isolated PostgreSQL tests")
    url = make_url(url)
    if (url.drivername != "postgresql+psycopg" or url.host not in ("localhost", "127.0.0.1", "::1")
            or not url.database or not url.database.endswith("_test") or url.query):
        pytest.fail("Quota tests require a dedicated local postgresql+psycopg *_test database")
    schema = "gemini_test_" + uuid4().hex
    options = {"options": f"-c search_path={schema} -c statement_timeout=5000"}
    first, second = (create_engine(url, connect_args=options) for _ in range(2))
    try:
        with first.begin() as conn:
            assert conn.scalar(text("SELECT current_database()")) == url.database
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            gemini_call_state.create(conn)
        yield first, second
    finally:
        with first.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        first.dispose()
        second.dispose()


def expire(engine, column, *, target=PRIMARY, scope="quota:project-one"):
    assert column in {"blocked_until", "lease_until"}
    with engine.begin() as conn:
        conn.execute(text(f"""
            UPDATE gemini_call_state SET {column} = clock_timestamp() - interval '1 second'
            WHERE scope = :scope AND target = :target
        """), {"scope": scope, "target": target})


def test_concurrent_workers_share_one_probe_and_release_all_connections(engines):
    first, second = engines
    one = PostgresGeminiQuota(first, "project-one")
    two = PostgresGeminiQuota(second, "project-one")
    one.finish(PRIMARY, one.admit(PRIMARY, 10), {PRIMARY: Cooldown("daily", 90, True)})
    assert two.admit(PRIMARY, 10).blocked == "daily"
    assert two.admit(FALLBACK, 10).blocked is None
    expire(first, "blocked_until")

    workers = [one, two] * 4
    barrier = Barrier(len(workers))

    def admit(worker):
        barrier.wait(timeout=5)
        return worker, worker.admit(PRIMARY, 10)

    with ThreadPoolExecutor(max_workers=len(workers)) as executor:
        admissions = list(executor.map(admit, workers))
    probes = [(worker, admission) for worker, admission in admissions if admission.token]
    assert len(probes) == 1
    assert sum(admission.blocked == "probe_in_progress" for _, admission in admissions) == len(workers) - 1
    assert first.pool.checkedout() == second.pool.checkedout() == 0

    worker, probe = probes[0]
    worker.finish(PRIMARY, probe, {}, success=True)
    allowed = two.admit(PRIMARY, 10)
    assert allowed.blocked is None and allowed.token is None


def test_stale_response_and_expired_lease_cannot_clear_newer_cooldown(engines):
    first, second = engines
    one = PostgresGeminiQuota(first, "project-one")
    two = PostgresGeminiQuota(second, "project-one")
    old = one.admit(PRIMARY, 5)
    current = two.admit(PRIMARY, 5)
    two.finish(PRIMARY, current, {PRIMARY: Cooldown("temporary", 30, True)})
    one.finish(PRIMARY, old, {PRIMARY: Cooldown("daily", 3600, True)})
    assert one.admit(PRIMARY, 5).blocked == "temporary"

    expire(first, "blocked_until")
    stale_probe = one.admit(PRIMARY, 5)
    assert stale_probe.token
    expire(first, "lease_until")
    newer_probe = two.admit(PRIMARY, 5)
    assert newer_probe.token and newer_probe.token != stale_probe.token
    two.finish(PRIMARY, newer_probe, {PRIMARY: Cooldown("daily", 180, True)})
    one.finish(PRIMARY, stale_probe, {}, success=True)
    assert one.admit(PRIMARY, 5).blocked == "daily"


def test_project_cooldown_covers_models_and_isolates_other_projects(engines):
    first, second = engines
    one = PostgresGeminiQuota(first, "project-one")
    two = PostgresGeminiQuota(second, "project-one")
    independent = PostgresGeminiQuota(second, "project-two")
    one.finish(PRIMARY, one.admit(PRIMARY, 5), {PROJECT_TARGET: Cooldown("unknown", 30, False)})
    for model in (PRIMARY, FALLBACK):
        assert two.admit(model, 5).blocked == "unknown"
        assert independent.admit(model, 5).blocked is None
    expire(first, "blocked_until", target=PROJECT_TARGET)
    project_probe = two.admit(FALLBACK, 5)
    assert project_probe.token
    assert one.admit(PRIMARY, 5).blocked == "probe_in_progress"
    two.finish(FALLBACK, project_probe, {}, success=True)
    assert one.admit(PRIMARY, 5).blocked is None


def test_healthy_path_runs_one_query_and_no_write(engines):
    first, _ = engines
    statements = []

    @event.listens_for(first, "before_cursor_execute")
    def record(_conn, _cursor, statement, *_):
        statements.append(statement.strip())

    store = PostgresGeminiQuota(first, "project-one")
    admission = store.admit(PRIMARY, 5)
    store.finish(PRIMARY, admission, {}, success=True)
    assert len(statements) == 1
    assert statements[0].startswith("SELECT")


def test_case_preparation_lease_releases_connection_while_other_worker_is_rejected(engines):
    first, second = engines
    version_id = uuid4()
    with Session(first) as one, Session(second) as two:
        with CaseTemplateAnalysis._analysis_lock(one, version_id):
            assert first.pool.checkedout() == 0
            with pytest.raises(HTTPException, match="409"):
                with CaseTemplateAnalysis._analysis_lock(two, version_id):
                    pytest.fail("Concurrent preparation acquired the same version")
            assert second.pool.checkedout() == 0
        with CaseTemplateAnalysis._analysis_lock(two, version_id):
            assert second.pool.checkedout() == 0
