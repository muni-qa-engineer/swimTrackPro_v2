"""Runtime dependencies delegating to core.db connection pooling and targeted repositories."""

from core.db import get_compat_pg_connection


_load_data = None


def configure(*, get_pg_connection=None, load_data=None):
    global _load_data
    _load_data = load_data


def get_pg_connection():
    return get_compat_pg_connection()


def load_data():
    if _load_data is not None:
        return _load_data()
    raise RuntimeError("SwimTrackPro runtime load_data is deprecated; use targeted repositories.")
