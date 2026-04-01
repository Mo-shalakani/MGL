from __future__ import annotations

"""API key auth helpers.

Teaching note:
- Keep API-key validation in one place so all API routers enforce the same rules.
- Use constant-time comparison to avoid timing leaks.
"""

from typing import Optional
import secrets

from fastapi import HTTPException, status

from ..config import get_settings, Settings


_WEAK_API_KEYS = {
    "",
    "dev-api-key",
    "please-change-me",
    "changeme",
    "change-me",
    "default",
}


def _normalized_api_key(raw: str | None) -> str:
    return (raw or "").strip()


def require_api_key(provided_key: Optional[str]) -> None:
    """Raise 401 when API key auth fails."""
    expected = _normalized_api_key(get_settings().api_key)
    provided = _normalized_api_key(provided_key)
    if not expected:
        # Service misconfiguration should not silently permit access.
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="API key is not configured")
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")


def validate_api_key_settings_or_raise(settings: Settings) -> None:
    """Fail fast for unsafe API-key configuration in production."""
    env = (settings.app_env or "").strip().lower()
    key = _normalized_api_key(settings.api_key)
    if env != "prod":
        return
    if (not key) or (key.lower() in _WEAK_API_KEYS) or (len(key) < 24):
        raise RuntimeError(
            "Unsafe API_KEY for APP_ENV=prod. Set a strong random key (recommended >= 24 chars)."
        )

