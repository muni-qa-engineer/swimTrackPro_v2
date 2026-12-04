"""Shared pytest fixtures and DB cleanup helpers for isolated stp_v2 testing."""

import os
import sys
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

os.environ.setdefault("DB_SCHEMA", "stp_v2")

from app import create_app
from core.cache import invalidate_cache
from core.config import Config
from core.db import db_cursor
from core.security import reset_rate_limits


@pytest.fixture(scope="session")
def app():
    Config.DB_SCHEMA = "stp_v2"
    application = create_app()
    application.config["TESTING"] = True
    application.config["WTF_CSRF_ENABLED"] = False
    return application


@pytest.fixture()
def client(app):
    reset_rate_limits()
    invalidate_cache()
    with app.test_client() as test_client:
        yield test_client


@pytest.fixture()
def cleanup_phones():
    """Register synthetic 10-digit phones for automatic stp_v2 cleanup after test."""
    phones = []
    yield phones
    if not phones:
        return
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM accounts WHERE phone = ANY(%s)", (phones,))
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) LIKE '%test_stp_v2%@%'")


@pytest.fixture()
def cleanup_notices():
    """Register created notice IDs or prefixes for automatic stp_v2 cleanup."""
    messages = []
    yield messages
    if not messages:
        return
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM notices WHERE message = ANY(%s)", (messages,))
