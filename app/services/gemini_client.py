"""Shared Gemini transport, bounded attempts, and privacy-safe diagnostics."""
import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
import logging
import math
import time

from anyio import NoEventLoopError, from_thread
from fastapi import HTTPException
import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.core.api_errors import CodedHTTPException, ErrorCode, request_id_context
from app.core.config import settings as defaults
from app.core.performance import measure_operation
from app.services.gemini_quota import PostgresGeminiQuota, provider_error, quota_cooldowns, retry_delay

logger = logging.getLogger(__name__)
TRANSIENT_STATUSES = {500, 502, 503, 504}
_PROVIDER_STATUSES = {
    "RESOURCE_EXHAUSTED", "UNAVAILABLE", "INTERNAL", "UNAUTHENTICATED",
    "PERMISSION_DENIED", "INVALID_ARGUMENT", "NOT_FOUND", "DEADLINE_EXCEEDED",
    "FAILED_PRECONDITION",
}


def run_sync(fn):
    try:
        return from_thread.run(fn)
    except NoEventLoopError:
        pass
    return asyncio.run(fn())


def model_sequence(settings, operation):
    name = f"gemini_{operation}_models"
    return tuple(dict.fromkeys(model.strip() for model in getattr(settings, name, getattr(defaults, name)).split(",")))


def budget_seconds(settings, operation, default):
    return getattr(settings, f"gemini_{operation}_budget_seconds", 0) or default


def candidate_text(data):
    feedback = data.get("promptFeedback") if isinstance(data, dict) else None
    if isinstance(feedback, dict) and feedback.get("blockReason") not in (None, "BLOCK_REASON_UNSPECIFIED"):
        raise GeminiSafetyError
    candidate = data["candidates"][0]
    if not isinstance(candidate, dict):
        raise ValueError("Invalid Gemini candidate")
    finish = candidate.get("finishReason")
    if finish in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}:
        raise GeminiSafetyError
    if finish not in (None, "STOP"):
        raise ValueError("Incomplete Gemini result")
    parts = candidate["content"]["parts"]
    if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
        raise ValueError("Invalid Gemini candidate")
    return "".join(part.get("text", "") for part in parts if not part.get("thought"))


class GeminiSafetyError(ValueError):
    pass


class QuotaUnavailable(Exception):
    def __init__(self, classification, wait=None, retry_known=False):
        self.classification = classification
        self.wait = wait
        self.retry_known = retry_known
        self.eligible_at = time.monotonic() + wait if wait is not None else None


async def send_request(client, model, api_key, payload, timeout, budget):
    async with asyncio.timeout(budget):
        return await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key}, json=payload, timeout=timeout,
        )


class GeminiOperation:
    def __init__(self, operation, settings, deadline, attempt_limit):
        self.operation = operation
        self.settings = settings
        self.deadline = deadline
        self.limit = min(attempt_limit, getattr(settings, "gemini_max_attempts", 5))
        self.count = 0
        self.started = time.monotonic()
        self.request_id = request_id_context.get()
        self.model = None
        self.result = "failed"
        self.quota = None
        self.unavailable = {}
        self.fallback_reason = None
        self.last_retry_delay = None
        if getattr(settings, "gemini_quota_management_enabled", False):
            from app.db.session import engine
            self.quota = PostgresGeminiQuota(engine, settings.gemini_quota_project_id)

    @property
    def remaining(self):
        return self.deadline - time.monotonic()

    @property
    def can_attempt(self):
        return self.count < self.limit and self.remaining > 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        logger.info(
            "gemini_operation operation=%s result=%s successful_model=%s attempts=%s duration_ms=%s request_id=%s",
            self.operation, self.result, self.model if self.result == "validated" else None,
            self.count, int((time.monotonic() - self.started) * 1000), self.request_id,
        )

    def validated(self, model):
        if self.remaining <= 0:
            raise HTTPException(504, "The AI request took too long to complete.")
        self.result = "validated"
        self.model = model

    def quota_error(self, models):
        headers = None
        matching = [self.unavailable.get(model) for model in models]
        if self.quota and matching and all(
            failed and failed.retry_known and failed.wait is not None for failed in matching
        ):
            seconds = math.ceil(min(failed.eligible_at for failed in matching) - time.monotonic())
            if seconds > 0:
                headers = {"Retry-After": str(seconds)}
        self.result = "quota_exhausted"
        return CodedHTTPException(
            429, "AI is temporarily unavailable due to high usage. Please try again later.",
            code=ErrorCode.AI_QUOTA_EXHAUSTED, headers=headers,
        )

    def _unavailable(self, model, failure):
        self.unavailable[model] = failure
        self.fallback_reason = failure.classification
        return failure

    async def _store(self, fn, *args, deadline=None, **kwargs):
        remaining = self.remaining if deadline is None else min(self.remaining, deadline - time.monotonic())
        try:
            async with asyncio.timeout(remaining):
                with measure_operation("gemini_quota"):
                    return await asyncio.to_thread(fn, *args, **kwargs)
        except (SQLAlchemyError, TimeoutError) as exc:
            logger.warning("gemini_quota_store_failed operation=%s error_type=%s request_id=%s",
                           self.operation, type(exc).__name__, self.request_id)
            raise HTTPException(503, "AI is temporarily unavailable.") from None

    async def request(self, client, model, payload, timeout, budget=None, *, send=None):
        if not self.can_attempt:
            raise TimeoutError
        deadline = self.deadline if budget is None else min(self.deadline, time.monotonic() + budget)
        admission = None
        if self.quota:
            lease_seconds = max(0, deadline - time.monotonic()) + 5
            admission = await self._store(self.quota.admit, model, lease_seconds, deadline=deadline)
            if admission.blocked:
                logger.info("gemini_model_skipped operation=%s model=%s quota=%s cooldown_seconds=%s request_id=%s",
                            self.operation, model, admission.blocked, admission.wait, self.request_id)
                raise self._unavailable(model, QuotaUnavailable(admission.blocked, admission.wait, admission.retry_known))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError

        self.count += 1
        self.last_retry_delay = None
        started = time.monotonic()
        status = None
        response_ms = None
        provider_status = None
        classification = None
        cooldown_seconds = None
        reason = self.fallback_reason
        try:
            with measure_operation("gemini_retry") if self.count > 1 else nullcontext():
                with measure_operation("gemini_ai"):
                    if send is None:
                        response = await send_request(
                            client, model, self.settings.gemini_api_key, payload, timeout, remaining,
                        )
                    else:
                        response = await send(remaining)
            response_ms = int((time.monotonic() - started) * 1000)
            status = response.status_code
            error = provider_error(response)
            raw_status = error.get("status")
            if isinstance(raw_status, str) and raw_status in _PROVIDER_STATUSES:
                provider_status = raw_status
            now = datetime.now(UTC)
            cooldowns = quota_cooldowns(response, error, model, self.settings if self.quota else defaults, now)
            if cooldowns:
                cooldown = max(cooldowns.values(), key=lambda value: value.seconds)
                classification = cooldown.classification
                cooldown_seconds = cooldown.seconds
                if self.quota:
                    await self._store(self.quota.finish, model, admission, cooldowns)
                raise self._unavailable(model, QuotaUnavailable(classification, cooldown_seconds, cooldown.retry_known))
            if self.quota and admission.token:
                await self._store(self.quota.finish, model, admission, {}, success=200 <= status < 300)
            if status in TRANSIENT_STATUSES:
                self.last_retry_delay = retry_delay(response, error, now)
                self.fallback_reason = "provider_unavailable"
            return response
        except (TimeoutError, httpx.TimeoutException):
            self.fallback_reason = "timeout"
            raise
        finally:
            logger.info(
                "gemini_attempt operation=%s model=%s http_status=%s provider_status=%s quota=%s "
                "fallback_reason=%s cooldown_seconds=%s attempt=%s response_ms=%s request_id=%s",
                self.operation, model, status, provider_status, classification, reason, cooldown_seconds, self.count,
                response_ms if response_ms is not None else int((time.monotonic() - started) * 1000), self.request_id,
            )

    def request_sync(self, model, payload, timeout, budget=None):
        async def send():
            async with httpx.AsyncClient() as client:
                return await self.request(client, model, payload, timeout, budget)

        return run_sync(send)
