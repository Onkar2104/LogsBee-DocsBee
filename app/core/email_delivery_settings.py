"""Validated caller settings for selecting and authenticating email delivery."""

import os
import re
from pathlib import Path
from stat import S_ISREG
from typing import Literal
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from pydantic import Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class EmailDeliverySettings(BaseSettings):
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    email_delivery_mode: Literal["internal", "external"] = "internal"
    email_service_base_url: str = "http://127.0.0.1:8090/api/v1"
    email_service_client_name: str = ""
    email_service_key_id: str = ""
    email_service_private_key_path: Path | None = Field(default=None, repr=False)
    email_service_timeout_seconds: float = Field(default=5, gt=0, le=30)
    email_service_allow_local_http: bool = False
    _email_service_signing_key: RSAPrivateKey | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def validate_email_delivery(self):
        if self.email_delivery_mode == "internal":
            return self

        try:
            url = urlsplit(self.email_service_base_url)
            valid_url = (
                url.hostname
                and url.username is None
                and url.password is None
                and not url.query
                and not url.fragment
                and url.path.rstrip("/") == "/api/v1"
                and (url.port is None or 0 < url.port <= 65535)
                and not any(
                    char.isspace() or ord(char) < 32 for char in self.email_service_base_url
                )
                and (
                    url.scheme == "https"
                    or (
                        self.email_service_allow_local_http
                        and url.scheme == "http"
                        and url.hostname in {"127.0.0.1", "::1"}
                    )
                )
            )
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError(
                "EMAIL_SERVICE_BASE_URL must be an HTTPS /api/v1 URL or explicitly enabled loopback HTTP"
            )

        for name, value in (
            ("EMAIL_SERVICE_CLIENT_NAME", self.email_service_client_name),
            ("EMAIL_SERVICE_KEY_ID", self.email_service_key_id),
        ):
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", value):
                raise ValueError(f"{name} must be a registered service identifier")
        if self.email_service_private_key_path is None:
            raise ValueError("EMAIL_SERVICE_PRIVATE_KEY_PATH is required in external mode")
        try:
            metadata = self.email_service_private_key_path.stat()
            if not S_ISREG(metadata.st_mode) or (os.name != "nt" and metadata.st_mode & 0o077):
                raise ValueError
            signing_key = load_pem_private_key(
                self.email_service_private_key_path.read_bytes(), password=None
            )
            if not isinstance(signing_key, RSAPrivateKey) or signing_key.key_size < 2048:
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise ValueError(
                "EMAIL_SERVICE_PRIVATE_KEY_PATH must point to a restricted PEM RSA private key of at least 2048 bits"
            ) from None
        self._email_service_signing_key = signing_key
        return self

    @property
    def email_service_signing_key(self) -> RSAPrivateKey:
        if self._email_service_signing_key is None:
            raise RuntimeError("External email signing key is unavailable")
        return self._email_service_signing_key
