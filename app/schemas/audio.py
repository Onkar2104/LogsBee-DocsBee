"""Bounded signature checks before storage or transcription."""

from app.core.api_errors import FieldValidationError


def audio_media_type(content: bytes) -> str | None:
    """Identify supported containers. Decoding remains the provider's job."""
    if content.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in content[:4096]:
        return "audio/webm"
    if content.startswith(b"OggS\x00") and len(content) >= 27:
        return "audio/ogg"
    if content.startswith((b"RIFF", b"RF64")) and content[8:12] == b"WAVE":
        return "audio/wav"
    if len(content) >= 12 and content[4:8] == b"ftyp":
        return "audio/mp4"
    if content.startswith(b"fLaC"):
        return "audio/flac"
    if content.startswith(b"ID3") and len(content) >= 10:
        return "audio/mpeg"
    if content.startswith(b"ADIF"):
        return "audio/aac"
    if len(content) >= 7 and content[0] == 255 and content[1] & 0xE0 == 0xE0:
        # ADTS has the same sync prefix as MPEG but uses layer 00.
        if content[1] & 0xF6 == 0xF0:
            return "audio/aac"
        if content[1] & 6 and content[1] & 0x18 != 8:
            return "audio/mpeg"
    return None


def validate_audio(content: bytes, declared: str, language: str | None):
    media_type = audio_media_type(content)
    aliases = {"video/webm": "audio/webm", "audio/x-wav": "audio/wav"}
    if not media_type or (
        declared not in ("", "application/octet-stream")
        and aliases.get(declared, declared) != media_type
    ):
        raise FieldValidationError(["body", "file"], "audio_header", status=415)
    if language is not None and not language.strip():
        raise FieldValidationError(["query", "language"], "language_blank")
