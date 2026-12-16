from functools import lru_cache

from pydantic_settings import SettingsConfigDict

from app.core.env_paths import resolve_env_files


from app.core.email_delivery_settings import EmailDeliverySettings


class Settings(EmailDeliverySettings):
    app_name: str
    api_v1_prefix: str
    environment: str
    debug: bool
    database_url: str
    logsbee_user_api_base_url: str
    logsbee_user_api_timeout_seconds: float
    logsbee_authorization_context_enabled: bool = False
    logsbee_identity_read_coalescing_enabled: bool = False
    performance_timing_enabled: bool = False
    cors_origins: str

    # Server-side document formatting (Gemini free-tier model only)
    gemini_api_key: str = ""
    document_ai_timeout_seconds: float = 180.0
    document_ai_fallback_timeout_seconds: float = 60.0

    voicedocs_reminder_service_token: str = ""
    cron_enabled: bool = False
    cron_secret: str = ""
    cron_backup_enabled: bool = False
    cron_content_expiration_enabled: bool = False
    cron_expiration_notifications_enabled: bool = False
    content_retention_days: int = 15
    content_expiration_apply_enabled: bool = False
    verified_content_cleanup_enabled: bool = False
    cron_trash_cleanup_enabled: bool = False
    trash_cleanup_apply_enabled: bool = False
    cron_payment_reminders_enabled: bool = False
    payment_email_enabled: bool = False
    payment_reminder_worker_enabled: bool = False
    payment_reminder_email_enabled: bool = False
    payment_reminder_whatsapp_enabled: bool = False
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_graph_version: str = ""
    whatsapp_reminder_template: str = ""
    whatsapp_template_language: str = "en"
    email_provider: str = "mailjet"
    gmail_address: str = ""
    gmail_app_password: str = ""
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    mailjet_apikey_public: str = ""
    mailjet_apikey_private: str = ""
    mailjet_sender_email: str = ""

    # Comma-separated UUIDs of independently verified legal reviewers; empty denies review.
    legal_template_reviewer_ids: str = ""

    client_file_encryption_key: str = ""

    # Google OAuth
    google_client_id: str
    google_client_secret: str
    google_redirect_uri: str
    google_token_encryption_key: str
    frontend_app_url: str

    # Transcription
    transcription_provider: str
    whisper_model_size: str
    whisper_device: str
    whisper_compute_type: str
    whisper_cpu_threads: int
    whisper_batch_size: int

    # IndicConformer
    indicconformer_device: str

    model_config = SettingsConfigDict(
        # Process environment variables (Render) override both files.
        env_file=resolve_env_files(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
