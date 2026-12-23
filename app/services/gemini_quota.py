"""Interpret Gemini quota metadata and coordinate admission in PostgreSQL."""
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from email.utils import parsedate_to_datetime
import re
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text


def provider_error(response):
    if response.status_code < 400:
        return {}
    try:
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else None
        return error if isinstance(error, dict) else {}
    except ValueError:
        return {}


def retry_delay(response, error, now):
    """Use only valid HTTP dates, delta seconds, and protobuf durations."""
    delays = []
    value = getattr(response, "headers", {}).get("Retry-After", "").strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        delays.append(int(value))
    elif value:
        try:
            date = parsedate_to_datetime(value)
            delays.append(((date if date.tzinfo else date.replace(tzinfo=UTC)) - now).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    for detail in _details(error, "RetryInfo"):
        delay = detail.get("retryDelay")
        if isinstance(delay, str) and re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,9})?s", delay):
            delays.append(float(delay[:-1]))
    return max((delay for delay in delays if delay > 0), default=None)


def _details(error, name):
    details = error.get("details")
    if isinstance(details, list):
        for detail in details:
            if isinstance(detail, dict) and detail.get("@type") == f"type.googleapis.com/google.rpc.{name}":
                yield detail


def _quota_violations(error):
    for detail in _details(error, "QuotaFailure"):
        violations = detail.get("violations")
        if isinstance(violations, list):
            yield from (value for value in violations if isinstance(value, dict))
    for detail in _details(error, "ErrorInfo"):
        metadata = detail.get("metadata")
        if detail.get("reason") in {"RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED"} and isinstance(metadata, dict):
            yield {"quotaId": metadata.get("quota_limit"), "quotaMetric": metadata.get("quota_metric"),
                   "quotaDimensions": {"model": metadata["model"]} if metadata.get("model") else {},
                   "subject": metadata.get("consumer")}


@dataclass(frozen=True)
class Cooldown:
    classification: str
    seconds: float
    retry_known: bool


PROJECT_TARGET = ""


def quota_cooldowns(response, error, model, settings, now):
    # Authentication and invalid-request failures remain terminal even if the
    # body contains misleading or malformed quota details.
    status = response.status_code
    if error.get("status") in ("INVALID_ARGUMENT", "UNAUTHENTICATED", "PERMISSION_DENIED", "FAILED_PRECONDITION"):
        return {}
    if status != 429 and (status < 400 or status in {400, 401, 403, 404, 422}
                          or error.get("status") != "RESOURCE_EXHAUSTED"):
        return {}
    hints = retry_delay(response, error, now)
    cooldowns = {}
    for violation in _quota_violations(error):
        names = [violation.get(key) for key in ("quotaId", "quotaMetric", "description")]
        label = " ".join(re.sub(r"[^a-z0-9]", "", value.lower())
                         for value in names if isinstance(value, str))
        dimensions = violation.get("quotaDimensions")
        subject = violation.get("subject")
        quota_ids = [re.sub(r"[^a-z0-9]", "", value.lower())
                     for value in names[:2] if isinstance(value, str)]
        # A project subject can also accompany a per-model quota. Require
        # explicit project scope plus metadata that rules out a model bucket.
        project_subject = isinstance(subject, str) and bool(re.fullmatch(r"projects?(?:/|:)[\w-]+", subject))
        model_dimension = isinstance(dimensions, dict) and any("model" in key.lower() for key in dimensions)
        model_bucket = model_dimension or "permodel" in label
        explicit_project_bucket = any("perproject" in value for value in quota_ids)
        explicitly_project_only = explicit_project_bucket and (isinstance(dimensions, dict) or project_subject)
        target = PROJECT_TARGET if explicitly_project_only and not model_bucket else model
        if "perday" in label or "daily" in label:
            zone = ZoneInfo("America/Los_Angeles")
            tomorrow = now.astimezone(zone).date() + timedelta(days=1)
            reset = datetime.combine(tomorrow, time.min, zone).astimezone(UTC)
            cooldown = Cooldown("daily", max((reset - now).total_seconds(), hints or 0), True)
        elif "perminute" in label or "persecond" in label:
            cooldown = Cooldown("temporary", max(settings.gemini_temporary_cooldown_seconds, hints or 0),
                                hints is not None)
        else:
            cooldown = Cooldown("unknown", hints or settings.gemini_unknown_cooldown_seconds, hints is not None)
        previous = cooldowns.get(target)
        if previous is None or cooldown.seconds > previous.seconds:
            cooldowns[target] = cooldown
    return cooldowns or {
        model: Cooldown("unknown", hints or settings.gemini_unknown_cooldown_seconds, hints is not None),
    }


@dataclass(frozen=True)
class Admission:
    started: datetime
    token: UUID | None = None
    blocked: str | None = None
    wait: float | None = None
    retry_known: bool = False


_STATE = """
    SELECT clock_timestamp() AS checked_at, state.*
    FROM (VALUES (CAST(:model AS varchar)), (CAST('' AS varchar))) AS targets(target)
    LEFT JOIN gemini_call_state AS state ON state.scope = :scope AND state.target = targets.target
    ORDER BY state.target
"""


class PostgresGeminiQuota:
    def __init__(self, engine, project_id):
        self.engine = engine
        self.scope = f"quota:{project_id}"

    @staticmethod
    def _blocked(now, rows):
        active = [row for row in rows if row.blocked_until and row.blocked_until > now]
        if active:
            latest = max(active, key=lambda row: row.blocked_until)
            return Admission(now, blocked=latest.classification,
                             wait=(latest.blocked_until - now).total_seconds(),
                             retry_known=all(row.retry_known for row in active))
        if any(row.lease_until and row.lease_until > now for row in rows):
            return Admission(now, blocked="probe_in_progress")
        return None

    def admit(self, model, lease_seconds):
        params = {"scope": self.scope, "model": model}
        with self.engine.begin() as connection:
            rows = connection.execute(text(_STATE), params).all()
            now = rows[0].checked_at
            if blocked := self._blocked(now, rows):
                return blocked
            if not any(row.blocked_until for row in rows):
                return Admission(now)
            # Only a model or project coming out of cooldown pays for the
            # row locks. Acquire in deterministic order and recheck after waiting.
            rows = connection.execute(text("""
                SELECT clock_timestamp() AS checked_at, *
                FROM gemini_call_state WHERE scope = :scope AND target IN ('', :model)
                ORDER BY target FOR UPDATE
            """), params).all()
            now = rows[0].checked_at
            if blocked := self._blocked(now, rows):
                return blocked
            if not any(row.blocked_until for row in rows):
                return Admission(now)
            token = uuid4()
            connection.execute(text("""
                UPDATE gemini_call_state SET lease_token = :token,
                    lease_until = clock_timestamp() + :seconds * interval '1 second'
                WHERE scope = :scope AND target IN ('', :model) AND blocked_until IS NOT NULL
            """), {**params, "token": token, "seconds": lease_seconds})
            return Admission(now, token=token)

    def finish(self, model, admission, cooldowns, *, success=False):
        if not cooldowns and not admission.token:
            return
        with self.engine.begin() as connection:
            for target, cooldown in sorted(cooldowns.items()):
                connection.execute(text("""
                    INSERT INTO gemini_call_state (
                        scope, target, observed_at, blocked_until, classification, retry_known
                    ) VALUES (
                        :scope, :target, :started, clock_timestamp() + :seconds * interval '1 second',
                        :classification, :known
                    )
                    ON CONFLICT (scope, target) DO UPDATE SET
                        observed_at = excluded.observed_at,
                        blocked_until = greatest(gemini_call_state.blocked_until, excluded.blocked_until),
                        classification = CASE WHEN gemini_call_state.blocked_until > excluded.blocked_until
                            THEN gemini_call_state.classification ELSE excluded.classification END,
                        retry_known = CASE WHEN gemini_call_state.blocked_until > excluded.blocked_until
                            THEN gemini_call_state.retry_known ELSE excluded.retry_known END,
                        lease_token = NULL, lease_until = NULL
                    WHERE gemini_call_state.observed_at <= excluded.observed_at
                        AND (gemini_call_state.lease_token = :token
                             OR gemini_call_state.lease_until IS NULL
                             OR gemini_call_state.lease_until <= clock_timestamp())
                """), {"scope": self.scope, "target": target, "started": admission.started,
                       "seconds": cooldown.seconds, "classification": cooldown.classification,
                       "known": cooldown.retry_known, "token": admission.token})
            if admission.token:
                connection.execute(text("""
                    UPDATE gemini_call_state SET lease_token = NULL, lease_until = NULL,
                        blocked_until = CASE WHEN :success THEN NULL ELSE blocked_until END,
                        observed_at = greatest(observed_at, :started)
                    WHERE scope = :scope AND lease_token = :token AND target IN ('', :model)
                """), {"scope": self.scope, "token": admission.token,
                       "started": admission.started, "success": success,
                       "model": model})
