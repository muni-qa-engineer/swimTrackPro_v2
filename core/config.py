"""Centralized configuration for SwimTrackPro."""

import os

try:
    import config as _local_cfg
except ImportError:
    _local_cfg = None


def _get(name, default=""):
    env_val = os.getenv(name)
    if env_val is not None and env_val != "":
        return env_val
    if _local_cfg is not None and hasattr(_local_cfg, name):
        val = getattr(_local_cfg, name)
        if val is not None:
            return val
    return default


class Config:
    SECRET_KEY = _get("SECRET_KEY", "default_secret")
    DATABASE_URL = _get("DATABASE_URL", "")
    DB_SCHEMA = _get("DB_SCHEMA", "stp_v2")
    DB_POOL_MIN = int(_get("DB_POOL_MIN", 1))
    DB_POOL_MAX = int(_get("DB_POOL_MAX", 15))

    ADMIN_USERNAME = _get("ADMIN_USERNAME", "admin")
    ADMIN_PASSWORD = _get("ADMIN_PASSWORD", "password")

    PERMANENT_SESSION_DAYS = int(_get("PERMANENT_SESSION_DAYS", 5))  # 120 hours sliding inactivity window
    CURRENT_TERMS_VERSION = _get("CURRENT_TERMS_VERSION", "v2.0")
    CURRENT_TERMS_UPDATED_AT = _get("CURRENT_TERMS_UPDATED_AT", "16 Dec 2026")
    SESSION_COOKIE_NAME = "swimtrackpro_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"

    BREVO_API_KEY = _get("BREVO_API_KEY", "")
    BREVO_SENDER_EMAIL = _get("BREVO_SENDER_EMAIL", "swimtrackpro.updates@gmail.com")
    BREVO_SENDER_NAME = _get("BREVO_SENDER_NAME", "SwimTrackPro")
    ADMIN_ALERT_EMAIL = _get("ADMIN_ALERT_EMAIL", "swimtrackpro.updates@gmail.com")
    SMTP_EMAIL = _get("SMTP_EMAIL", "")
    SMTP_PASSWORD = _get("SMTP_PASSWORD", "")

    CLOUDINARY_CLOUD_NAME = _get("CLOUDINARY_CLOUD_NAME", "")
    CLOUDINARY_API_KEY = _get("CLOUDINARY_API_KEY", "")
    CLOUDINARY_API_SECRET = _get("CLOUDINARY_API_SECRET", "")

    GOOGLE_CLIENT_ID = _get("GOOGLE_CLIENT_ID", "")
    GOOGLE_CLIENT_SECRET = _get("GOOGLE_CLIENT_SECRET", "")
