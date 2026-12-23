"""Opt-in request timing without logging request data."""
import os
from contextlib import contextmanager
from functools import wraps
from contextvars import ContextVar
from sqlalchemy import event
from time import perf_counter

from starlette.datastructures import MutableHeaders


_metrics = ContextVar("performance_metrics", default=None)
_request_cache = ContextVar("performance_request_cache", default=None)
_CACHE_MISS = object()
_MAX_REQUEST_CACHE_ENTRIES = 8
_MAX_REQUEST_CACHE_BYTES = 2 * 1024 * 1024


def request_cache_get(key):
    cache = _request_cache.get()
    if cache is None:
        return _CACHE_MISS
    return cache["entries"].get(key, _CACHE_MISS)


def request_cache_has(key):
    cache = _request_cache.get()
    return cache is not None and key in cache["entries"]


def request_cache_set(key, value):
    cache = _request_cache.get()
    if cache is None or key in cache["entries"] or len(cache["entries"]) >= _MAX_REQUEST_CACHE_ENTRIES:
        return

    def size_of(item):
        if isinstance(item, str):
            return len(item.encode("utf-8"))
        if isinstance(item, (bytes, bytearray)):
            return len(item)
        if isinstance(item, dict):
            return sum(size_of(k) + size_of(v) for k, v in item.items())
        if isinstance(item, (list, tuple)):
            return sum(size_of(part) for part in item)
        return 0

    weight = size_of(value)
    if cache["size"] + weight > _MAX_REQUEST_CACHE_BYTES:
        return
    cache["entries"][key] = value
    cache["size"] += weight


EXTRA_METRICS = (
    "drive_connection", "drive_token", "drive_token_refresh", "drive_folder",
    "drive_file_search", "drive_http", "drive_download", "drive_upload",
    "content_checksum", "content_encoding", "content_decoding",
    "content_resolve", "content_hydrate", "content_staging", "content_backup",
    "docx_parse", "docx_generate", "gemini_ai", "gemini_retry", "gemini_compile", "gemini_quota",
    "document_serialization", "repository_content",
)


def measure(name):
    if name not in ("auth", "identity", *EXTRA_METRICS):
        raise ValueError("Unknown performance metric")

    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            metrics = _metrics.get()
            if metrics is None:
                return fn(*args, **kwargs)
            started = perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                metrics[name] += (perf_counter() - started) * 1000
                metrics[name + "_calls"] += 1
        return wrapped
    return decorate


@contextmanager
def measure_operation(name):
    """Time an operation block without retaining arguments or result data."""
    if name not in EXTRA_METRICS:
        raise ValueError("Unknown performance metric")
    metrics = _metrics.get()
    if metrics is None:
        yield
        return
    started = perf_counter()
    try:
        yield
    finally:
        metrics[name] += (perf_counter() - started) * 1000
        metrics[name + "_calls"] += 1


def install_db_timing(engine):
    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, executemany):
        metrics = _metrics.get()
        if metrics is not None:
            context._performance_start = perf_counter()
            metrics["queries"] += 1

    def finish(context):
        metrics = _metrics.get()
        started = getattr(context, "_performance_start", None)
        if metrics is not None and started is not None:
            metrics["db"] += (perf_counter() - started) * 1000
            context._performance_start = None

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cursor, statement, parameters, context, executemany):
        finish(context)

    @event.listens_for(engine, "handle_error")
    def failed(exception_context):
        if exception_context.execution_context is not None:
            finish(exception_context.execution_context)


class PerformanceMiddleware:
    def __init__(self, app):
        self.app = app
        configured = os.getenv("PERFORMANCE_TIMING_ENABLED")
        if configured is None:
            from app.core.config import settings
            self.enabled = settings.performance_timing_enabled
        else:
            self.enabled = configured.lower() == "true"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cache_token = _request_cache.set({"entries": {}, "size": 0})
        if not self.enabled:
            try:
                await self.app(scope, receive, send)
            finally:
                _request_cache.reset(cache_token)
            return
        started = perf_counter()
        metrics = {"db": 0.0, "queries": 0, "auth": 0.0, "auth_calls": 0, "identity": 0.0, "identity_calls": 0}
        for name in EXTRA_METRICS:
            metrics[name] = 0.0
            metrics[name + "_calls"] = 0
        token = _metrics.set(metrics)

        async def timed_send(message):
            if message["type"] == "http.response.start":
                elapsed = (perf_counter() - started) * 1000
                headers = MutableHeaders(scope=message)
                parts = [
                    f'app;dur={elapsed:.2f}', f'db;dur={metrics["db"]:.2f}',
                    f'db_queries;desc="{metrics["queries"]}"',
                    f'auth;dur={metrics["auth"]:.2f}',
                    f'auth_calls;desc="{metrics["auth_calls"]}"',
                    f'identity;dur={metrics["identity"]:.2f}',
                    f'identity_calls;desc="{metrics["identity_calls"]}"',
                ]
                for name in EXTRA_METRICS:
                    parts.extend((f'{name};dur={metrics[name]:.2f}',
                                  f'{name}_calls;desc="{metrics[name + "_calls"]}"'))
                headers["Server-Timing"] = ", ".join(parts)
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        finally:
            _metrics.reset(token)
            _request_cache.reset(cache_token)
