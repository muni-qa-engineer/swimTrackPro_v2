"""Pooled PostgreSQL connection manager with per-request connection reuse via flask.g."""

from contextlib import contextmanager
import threading
import psycopg2
from psycopg2 import pool
from flask import g, has_app_context

from core.config import Config

_pool_lock = threading.Lock()
_db_pool = None


def get_pool():
    global _db_pool
    if _db_pool is None:
        with _pool_lock:
            if _db_pool is None:
                if not Config.DATABASE_URL:
                    raise RuntimeError("DATABASE_URL is not configured")
                _db_pool = pool.ThreadedConnectionPool(
                    minconn=Config.DB_POOL_MIN,
                    maxconn=Config.DB_POOL_MAX,
                    dsn=Config.DATABASE_URL,
                    connect_timeout=10,
                )
    return _db_pool


def reset_pool():
    """Close and reset pool (used if DB_SCHEMA or config changes in tests)."""
    global _db_pool
    with _pool_lock:
        if _db_pool is not None:
            _db_pool.closeall()
            _db_pool = None


def _borrow_conn():
    p = get_pool()
    conn = p.getconn()
    try:
        if conn.closed:
            p.putconn(conn, close=True)
            conn = p.getconn()
        # Ensure schema search_path is enforced even on reused pooled connections
        with conn.cursor() as cur:
            safe_schema = "".join(ch for ch in (Config.DB_SCHEMA or "stp_v2") if ch.isalnum() or ch == "_")
            cur.execute(f"SET search_path TO {safe_schema}")
        conn.commit()
    except psycopg2.Error:
        try:
            p.putconn(conn, close=True)
        except Exception:
            pass
        conn = p.getconn()
        with conn.cursor() as cur:
            safe_schema = "".join(ch for ch in (Config.DB_SCHEMA or "stp_v2") if ch.isalnum() or ch == "_")
            cur.execute(f"SET search_path TO {safe_schema}")
        conn.commit()
    return conn


def get_db():
    """Return the single pooled PostgreSQL connection bound to the current Flask request."""
    if has_app_context():
        conn = getattr(g, "_db_conn", None)
        if conn is None or conn.closed:
            conn = _borrow_conn()
            g._db_conn = conn
        return conn
    return _borrow_conn()


def release_request_db(exc=None):
    """Teardown hook returning the request's connection back to the pool."""
    conn = getattr(g, "_db_conn", None)
    if conn is not None:
        g._db_conn = None
        try:
            if exc is not None:
                conn.rollback()
            else:
                # Commit any clean read/write state or clear idle-in-transaction
                conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
        try:
            get_pool().putconn(conn, close=bool(conn.closed))
        except Exception:
            pass


@contextmanager
def db_cursor(commit=False):
    """Context manager yielding a cursor on the shared request connection."""
    conn = get_db()
    cur = conn.cursor()
    try:
        yield cur
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        if not has_app_context():
            try:
                get_pool().putconn(conn, close=bool(conn.closed))
            except Exception:
                pass


def init_db(app):
    """Attach automatic per-request connection cleanup to a Flask app."""
    app.teardown_appcontext(release_request_db)


class _RequestConnectionProxy:
    """Compatibility proxy so legacy .close() calls commit/no-op while keeping the pooled request connection alive."""

    def __init__(self, conn, pooled_direct=False):
        self._conn = conn
        self._pooled_direct = pooled_direct

    def cursor(self, *args, **kwargs):
        return self._conn.cursor(*args, **kwargs)

    def commit(self):
        return self._conn.commit()

    def rollback(self):
        return self._conn.rollback()

    def close(self):
        if self._pooled_direct:
            try:
                self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
            try:
                get_pool().putconn(self._conn, close=bool(self._conn.closed))
            except Exception:
                pass
        else:
            # Inside Flask request: release at teardown_appcontext; clear uncommitted state safely
            try:
                if not self._conn.closed:
                    self._conn.commit()
            except Exception:
                try:
                    self._conn.rollback()
                except Exception:
                    pass

    def __getattr__(self, item):
        return getattr(self._conn, item)

    def __del__(self):
        if getattr(self, "_pooled_direct", False) and getattr(self, "_conn", None) is not None:
            try:
                self.close()
            except Exception:
                pass
            self._conn = None


def get_compat_pg_connection():
    """Return a request-scoped pooled connection wrapped for legacy .close() callers."""
    if has_app_context():
        return _RequestConnectionProxy(get_db(), pooled_direct=False)
    return _RequestConnectionProxy(_borrow_conn(), pooled_direct=True)
