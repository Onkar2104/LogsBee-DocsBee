from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.performance import PerformanceMiddleware


def make_app():
    app = FastAPI()
    app.add_middleware(PerformanceMiddleware)

    @app.get("/probe")
    def probe():
        return {"ok": True}

    return app


def test_timing_enabled(monkeypatch):
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    with TestClient(make_app()) as client:
        response = client.get("/probe")
        assert response.json() == {"ok": True}
        timing = response.headers["Server-Timing"]
        assert timing.startswith("app;dur=")
        assert float(timing.split(",")[0].split("=")[1]) >= 0
        assert client.get("/missing").status_code == 404
        assert "Server-Timing" in client.get("/missing").headers


def test_timing_disabled_by_default(monkeypatch):
    from app.core.config import settings
    monkeypatch.delenv("PERFORMANCE_TIMING_ENABLED", raising=False)
    monkeypatch.setattr(settings, "performance_timing_enabled", False)
    with TestClient(make_app()) as client:
        assert "Server-Timing" not in client.get("/probe").headers


def test_timing_reads_dotenv_backed_settings(monkeypatch):
    from app.core.config import settings
    monkeypatch.delenv("PERFORMANCE_TIMING_ENABLED", raising=False)
    monkeypatch.setattr(settings, "performance_timing_enabled", True)
    with TestClient(make_app()) as client:
        assert "Server-Timing" in client.get("/probe").headers


def test_database_timing(monkeypatch):
    from sqlalchemy import create_engine, text
    from app.core.performance import install_db_timing
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    engine = create_engine("sqlite://")
    install_db_timing(engine)
    app = make_app()

    @app.get("/sql")
    def sql():
        with engine.connect() as conn:
            conn.execute(text("select 1"))
            conn.execute(text("select 2"))
        return {"ok": True}

    try:
        with TestClient(app) as client:
            timing = client.get("/sql").headers["Server-Timing"]
            assert 'db_queries;desc="2"' in timing
            assert "db;dur=" in timing
            assert 'db_queries;desc="0"' in client.get("/probe").headers["Server-Timing"]
    finally:
        engine.dispose()


def test_nested_operation_timing(monkeypatch):
    from app.core.performance import measure
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    app = make_app()

    @measure("identity")
    def lookup():
        return True

    @measure("auth")
    def authenticate():
        return lookup()

    @app.get("/auth-probe")
    def probe():
        return {"ok": authenticate()}

    with TestClient(app) as client:
        response = client.get("/auth-probe")
        assert response.json() == {"ok": True}
        timing = response.headers["Server-Timing"]
        assert 'auth_calls;desc="1"' in timing
        assert 'identity_calls;desc="1"' in timing
        assert 'auth_calls;desc="0"' in client.get("/probe").headers["Server-Timing"]


def test_failed_operation_timing(monkeypatch):
    from fastapi import HTTPException
    from app.core.performance import measure
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    app = make_app()

    @measure("auth")
    def reject():
        raise HTTPException(401, "Rejected")

    @app.get("/reject")
    def probe():
        reject()

    with TestClient(app) as client:
        response = client.get("/reject")
        assert response.status_code == 401
        assert 'auth_calls;desc="1"' in response.headers["Server-Timing"]


def test_granular_storage_timing_is_nested_in_one_header(monkeypatch):
    from app.core.performance import measure, measure_operation
    monkeypatch.setenv("PERFORMANCE_TIMING_ENABLED", "true")
    app = make_app()

    @measure("drive_http")
    def request():
        with measure_operation("drive_file_search"):
            raise RuntimeError("provider failure")

    @app.get("/drive-probe")
    def probe():
        try:
            request()
        except RuntimeError:
            return {"ok": False}

    with TestClient(app) as client:
        response = client.get("/drive-probe")
        timing = response.headers["Server-Timing"]
        assert response.json() == {"ok": False}
        assert 'drive_http_calls;desc="1"' in timing
        assert 'drive_file_search_calls;desc="1"' in timing
        assert len(response.headers.get_list("Server-Timing")) == 1
