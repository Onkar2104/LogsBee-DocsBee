from app.core.performance import measure
from app.core.api_errors import request_id_context
from uuid import UUID
import httpx
from threading import Lock
from http.cookiejar import CookieJar, DefaultCookiePolicy
from fastapi import HTTPException, status

from app.core.config import settings
from app.schemas.logsbee import LogsbeeUserContext


def _identity_headers(token: str) -> dict[str, str]:
    headers = {"Authorization": "Bearer " + token}
    if request_id := request_id_context.get():
        headers["X-Request-ID"] = request_id
    return headers


class _RejectCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False


class LogsbeeClient:
    """Small HTTP client for the Logsbee User Management API."""

    def __init__(self) -> None:
        self.base_url = settings.logsbee_user_api_base_url.rstrip("/")
        self.timeout = settings.logsbee_user_api_timeout_seconds
        self._lock = Lock()
        self._client = None

    def _get_client(self) -> httpx.Client:
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(
                    base_url=self.base_url,
                    timeout=httpx.Timeout(self.timeout, connect=5.0),
                    limits=httpx.Limits(
                        max_connections=20,
                        max_keepalive_connections=10,
                        keepalive_expiry=30.0,
                    ),
                    cookies=CookieJar(policy=_RejectCookies()),
                    follow_redirects=False,
                )
            return self._client

    def close(self) -> None:
        # Call only after outstanding requests have drained.
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


    @measure("identity")
    def get_current_user(self, access_token: str) -> LogsbeeUserContext:
        try:
            response = self._get_client().get(
                ("/api/users/authorization-context" if settings.logsbee_authorization_context_enabled
                 else "/api/users/me"),
                headers=_identity_headers(access_token),
            )

            if response.status_code in (401, 403):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired Logsbee access token",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            if response.is_error:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Logsbee User Management API returned an error",
                )

            try:
                return LogsbeeUserContext.model_validate(response.json())
            except (ValueError, TypeError):
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Logsbee returned an invalid user context",
                )

        except httpx.TimeoutException:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Logsbee User Management API timed out",
            )
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Logsbee User Management API is unavailable",
            )

    @measure("identity")
    def get_member_summary(self, access_token: str, user_id) -> dict:
        """Fetch a same-account member identity from Logsbee."""
        try:
            response = self._get_client().get(
                f"/api/users/membership/{user_id}",
                headers=_identity_headers(access_token),
            )
            if response.status_code in (401, 403):
                raise HTTPException(status_code=403, detail="Unable to verify target user access.")
            if response.status_code == 404:
                return {}
            if response.is_error:
                raise HTTPException(status_code=502, detail="Logsbee could not retrieve member details.")
            return response.json()
        except httpx.TimeoutException:
            raise HTTPException(status_code=503, detail="Logsbee User Management API timed out.")
        except httpx.RequestError:
            raise HTTPException(status_code=503, detail="Logsbee User Management API is unavailable.")

    @measure("identity")
    def verify_same_account_member(self, access_token: str, user_id) -> None:
        """Ask Logsbee to verify that a target user belongs to the caller's account."""
        try:
            response = self._get_client().get(
                f"/api/users/membership/{user_id}",
                headers=_identity_headers(access_token),
            )
            if response.status_code in (401, 403):
                raise HTTPException(status_code=403, detail="Unable to verify target user's account membership.")
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="Target user is not in your account.")
            if response.is_error:
                raise HTTPException(status_code=502, detail="Logsbee could not verify target user membership.")
        except httpx.TimeoutException:
            raise HTTPException(status_code=503, detail="Logsbee User Management API timed out.")
        except httpx.RequestError:
            raise HTTPException(status_code=503, detail="Logsbee User Management API is unavailable.")

    @measure("identity")
    def get_reminder_admins(self, account_id=None):
        secret = settings.voicedocs_reminder_service_token
        if len(secret) < 32:
            raise RuntimeError("Reminder service token is not configured.")
        try:
            response = self._get_client().get(
                "/api/internal/voicedocs/reminder-admins",
                params={"account_id": str(account_id)} if account_id else {},
                headers=_identity_headers(secret),
            )
            response.raise_for_status()
            rows = response.json()["items"]
            result = [(UUID(row["account_id"]), UUID(row["user_id"]), row["organization"]) for row in rows]
            if any(not isinstance(n, str) or not n.strip() or (account_id is not None and a != account_id) for a, _, n in result):
                raise ValueError("Invalid reminder identity")
            return result
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("Reminder identity verification failed.") from None


logsbee_client = LogsbeeClient()
