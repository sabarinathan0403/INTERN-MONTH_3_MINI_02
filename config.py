"""Application configuration loaded from environment variables."""

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _resolve_db_path(raw_path: str | None) -> str:
    """Resolve database path relative to project root if not absolute."""
    target = Path(raw_path or "instance/eventsync.db")
    if not target.is_absolute():
        target = BASE_DIR / target
    target.parent.mkdir(parents=True, exist_ok=True)
    return str(target)


class Config:
    """Base configuration for EventSync - Live Workshop Check-In."""

    PROJECT_TITLE = "EventSync - Live Workshop Check-In"
    FLASK_ENV = os.environ.get("FLASK_ENV", "development")

    _env_secret = os.environ.get("SECRET_KEY", "").strip()
    if _env_secret and _env_secret != "replace-with-a-long-random-secret-string":
        SECRET_KEY = _env_secret
    elif FLASK_ENV == "production":
        raise RuntimeError("SECRET_KEY must be set via environment in production.")
    else:
        # Ephemeral runtime key for local dev/testing so no secret is committed.
        SECRET_KEY = secrets.token_hex(32)

    DATABASE_PATH = _resolve_db_path(os.environ.get("DATABASE_PATH"))
    TOKEN_TTL_SECONDS = int(os.environ.get("TOKEN_TTL_SECONDS", "180"))
    STALE_THRESHOLD_SECONDS = int(os.environ.get("STALE_THRESHOLD_SECONDS", "10"))
    PORT = int(os.environ.get("PORT", "5000"))

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = FLASK_ENV == "production"
    WTF_CSRF_TIME_LIMIT = 3600

    # Minimal synthetic privacy policy enforcement
    ALLOWED_ROLES = ("organizer", "checker", "participant")


class TestConfig(Config):
    """Isolated configuration for automated tests."""

    TESTING = True
    FLASK_ENV = "testing"
    SECRET_KEY = secrets.token_hex(32)
    TOKEN_TTL_SECONDS = 120
    STALE_THRESHOLD_SECONDS = 10
