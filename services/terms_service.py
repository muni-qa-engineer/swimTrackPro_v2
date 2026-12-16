"""Terms & Conditions version tracking and user consent persistence service."""

import threading

from core.config import Config
from core.db import get_db
from core.security import clean_phone

_CONSENT_COL_LOCK = threading.Lock()
_CONSENT_COLS_READY = False


def get_terms_metadata():
    """Return active Terms version string and human-readable last-updated date."""
    return {
        "version": str(Config.CURRENT_TERMS_VERSION or "v2.0").strip(),
        "updated_at": str(Config.CURRENT_TERMS_UPDATED_AT or "16 Dec 2026").strip(),
    }


def ensure_account_consent_columns():
    """Idempotently add consent tracking columns to accounts once per process."""
    global _CONSENT_COLS_READY
    if _CONSENT_COLS_READY:
        return
    with _CONSENT_COL_LOCK:
        if _CONSENT_COLS_READY:
            return
        try:
            conn = get_db()
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS consent_accepted BOOLEAN DEFAULT FALSE")
                cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS consent_version VARCHAR(20) DEFAULT ''")
                cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS consent_accepted_at TIMESTAMP")
                cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS consent_ip TEXT DEFAULT ''")
                conn.commit()
            _CONSENT_COLS_READY = True
        except Exception:
            pass


def get_user_consent_version(role, account_id=None, phone=None, trainer_username=None):
    """Fetch stored consent_version for guest account or trainer from PostgreSQL."""
    clean_role = str(role or "").strip().lower()
    if clean_role == "admin":
        return get_terms_metadata()["version"]

    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        if clean_role == "trainer":
            t_user = (trainer_username or "").strip()
            if not t_user:
                return ""
            cur.execute(
                "SELECT COALESCE(consent_version, ''), COALESCE(consent_accepted, FALSE) FROM trainers WHERE LOWER(username) = LOWER(%s) LIMIT 1",
                (t_user,),
            )
            row = cur.fetchone()
            if not row or not row[1]:
                return ""
            return (row[0] or "").strip()

        if clean_role == "guest":
            clean_p = clean_phone(phone) if phone else ""
            if account_id:
                cur.execute(
                    "SELECT COALESCE(consent_version, ''), COALESCE(consent_accepted, FALSE) FROM accounts WHERE id = %s LIMIT 1",
                    (account_id,),
                )
            elif len(clean_p) == 10:
                cur.execute(
                    "SELECT COALESCE(consent_version, ''), COALESCE(consent_accepted, FALSE) FROM accounts WHERE phone = %s LIMIT 1",
                    (clean_p,),
                )
            else:
                return ""
            row = cur.fetchone()
            if not row or not row[1]:
                return ""
            return (row[0] or "").strip()
    return ""


def record_user_consent(role, version=None, ip_addr="", account_id=None, phone=None, trainer_username=None):
    """Persist consent acceptance + version + timestamp + IP for guest or trainer."""
    clean_role = str(role or "").strip().lower()
    ver = (version or get_terms_metadata()["version"]).strip()[:20]
    ip_str = str(ip_addr or "")[:120]

    ensure_account_consent_columns()
    conn = get_db()
    with conn.cursor() as cur:
        if clean_role == "trainer":
            t_user = (trainer_username or "").strip()
            if not t_user:
                return False
            cur.execute(
                """
                UPDATE trainers
                SET consent_accepted = TRUE,
                    consent_version = %s,
                    consent_accepted_at = CURRENT_TIMESTAMP,
                    consent_ip = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE LOWER(username) = LOWER(%s)
                """,
                (ver, ip_str, t_user),
            )
            conn.commit()
            return (cur.rowcount or 0) > 0

        if clean_role == "guest":
            clean_p = clean_phone(phone) if phone else ""
            if account_id:
                cur.execute(
                    """
                    UPDATE accounts
                    SET consent_accepted = TRUE,
                        consent_version = %s,
                        consent_accepted_at = CURRENT_TIMESTAMP,
                        consent_ip = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    """,
                    (ver, ip_str, account_id),
                )
            elif len(clean_p) == 10:
                cur.execute(
                    """
                    UPDATE accounts
                    SET consent_accepted = TRUE,
                        consent_version = %s,
                        consent_accepted_at = CURRENT_TIMESTAMP,
                        consent_ip = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE phone = %s
                    """,
                    (ver, ip_str, clean_p),
                )
            else:
                return False
            conn.commit()
            return (cur.rowcount or 0) > 0
    return False


def resolve_session_consent_state(session_obj):
    """Return True if the active guest/trainer session still needs to accept current Terms."""
    if not session_obj or "user_name" not in session_obj:
        return False
    role = str(session_obj.get("role") or "guest").strip().lower()
    if role not in ("guest", "trainer"):
        return False

    current_ver = get_terms_metadata()["version"]
    cached_ver = session_obj.get("consent_version")
    if cached_ver is None:
        db_ver = get_user_consent_version(
            role,
            account_id=session_obj.get("account_id"),
            phone=session_obj.get("guest_phone") or session_obj.get("phone"),
            trainer_username=session_obj.get("trainer_username") or session_obj.get("user_name"),
        )
        session_obj["consent_version"] = db_ver
        cached_ver = db_ver

    return str(cached_ver or "").strip() != current_ver
