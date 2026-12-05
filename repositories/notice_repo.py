"""Repository for cached settings, pricing plans, promotions, notices, gallery, and OTPs."""

import json
import time
from core.cache import get_cached, invalidate_cache
from core.db import get_db

NOTICE_RETENTION_DAYS = 7
_PURGE_COOLDOWN_SECONDS = 3600
_LAST_NOTICE_PURGE_AT = 0.0


def purge_expired_notices(force=False):
    """Auto-delete Admin/Trainer notices older than 7 days (throttled once per hour)."""
    global _LAST_NOTICE_PURGE_AT
    now = time.monotonic()
    if not force and (now - _LAST_NOTICE_PURGE_AT) < _PURGE_COOLDOWN_SECONDS:
        return 0
    _LAST_NOTICE_PURGE_AT = now
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM notices WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '7 days'"
            )
            deleted = cur.rowcount or 0
            conn.commit()
        return deleted
    except Exception:
        return 0


def get_app_setting(key, default=""):
    settings = get_all_settings()
    return settings.get(key, default)


def get_all_settings():
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT setting_key, setting_value FROM app_settings")
            return {r[0]: r[1] for r in cur.fetchall()}

    return get_cached("settings:all", 60, _load)


def set_app_setting(key, value):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (setting_key, setting_value, updated_at)
            VALUES (%s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (setting_key) DO UPDATE
                SET setting_value = EXCLUDED.setting_value,
                    updated_at = CURRENT_TIMESTAMP
            """,
            (key, str(value or "")),
        )
        conn.commit()
    invalidate_cache("settings:")


def get_pricing_plans():
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT package_key, display_name, category, base_price, sessions_count, discount_percentage FROM pricing_plans")
            return [
                {
                    "package_key": r[0],
                    "display_name": r[1],
                    "category": r[2],
                    "base_price": int(r[3]),
                    "sessions_count": r[4],
                    "discount_percentage": int(r[5] or 0),
                }
                for r in cur.fetchall()
            ]

    return get_cached("pricing:plans", 60, _load)


def update_pricing_plan_price(package_key, base_price):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE pricing_plans SET base_price = %s, updated_at = CURRENT_TIMESTAMP WHERE package_key = %s",
            (int(base_price), package_key),
        )
        conn.commit()
    invalidate_cache("pricing:")


def get_active_promotion():
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, promo_key, event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active, updated_at
                FROM promotions
                WHERE is_active = TRUE
                ORDER BY updated_at DESC
                LIMIT 1
                """
            )
            r = cur.fetchone()
            if not r:
                return None
            ts = r[9].timestamp() if r[9] else 0
            slug = "_".join((r[2] or "promo").lower().split())[:30]
            return {
                "id": r[0],
                "promo_key": r[1],
                "event_name": r[2],
                "badge_text": r[3] or "SPECIAL OFFER",
                "message": r[4],
                "cta_text": r[5] or "View Plans",
                "cta_url": r[6] or "/#plans",
                "banner_theme": r[7] or "ocean",
                "is_active": bool(r[8]),
                "promo_version_id": f"promo_{slug}_{int(ts)}",
            }

    return get_cached("promotion:active", 60, _load)


def get_published_gallery_photos(limit=40):
    def _load():
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT g.id, g.photo_url, COALESCE(g.trainer_username, ''),
                       COALESCE(t.name, g.display_label, 'Doorstep Coaching'),
                       COALESCE(t.id_number, 'STP-COACH'),
                       g.section, g.caption, g.created_at
                FROM gallery_photos g
                LEFT JOIN trainers t ON LOWER(t.username) = LOWER(g.trainer_username)
                WHERE g.is_published = TRUE
                ORDER BY g.id DESC
                LIMIT %s
                """,
                (limit,),
            )
            section_labels = {
                "coaching": "Doorstep Coaching",
                "achievements": "Achievements",
                "swimmers": "Swimmers in Action",
            }
            return [
                {
                    "id": r[0],
                    "url": r[1],
                    "photo_url": r[1],
                    "coach_username": r[2],
                    "coach_name": r[3],
                    "author": r[3] or "SwimTrackPro Academy",
                    "is_coach": bool(r[2]),
                    "coach_id": r[4],
                    "section": r[5] or "coaching",
                    "category": (r[5] or "coaching").lower(),
                    "category_label": section_labels.get((r[5] or "coaching").lower(), "Gallery"),
                    "caption": r[6] or "",
                    "created_at": r[7].strftime("%Y-%m-%d") if hasattr(r[7], "strftime") else str(r[7] or ""),
                }
                for r in cur.fetchall()
            ]

    return get_cached("gallery:published", 60, _load)


def get_notices_for_user(role, identifier, trainer_usernames=None):
    if not role or not identifier:
        return {"unread_notices_count": 0, "all_notices": []}
    purge_expired_notices()
    conn = get_db()
    notices = []
    unread_count = 0
    with conn.cursor() as cur:
        if role == "admin":
            cur.execute(
                "SELECT id, author_type, author_name, message, created_at, author_id FROM notices "
                "WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '7 days' ORDER BY created_at DESC"
            )
            for r in cur.fetchall():
                notices.append({
                    "id": r[0], "author_type": r[1], "author_name": r[2],
                    "message": r[3], "created_at": r[4], "author_id": r[5], "is_read": True,
                })
        elif role == "trainer":
            cur.execute(
                """
                SELECT n.id, n.author_type, n.author_name, n.message, n.created_at, nr.id, n.author_id, nr.is_dismissed
                FROM notices n
                LEFT JOIN notice_reads nr ON nr.notice_id = n.id AND nr.user_type = 'trainer' AND nr.user_id = %s
                WHERE n.created_at >= CURRENT_TIMESTAMP - INTERVAL '7 days'
                  AND (n.author_type = 'admin' OR (n.author_type = 'trainer' AND LOWER(n.author_id) = LOWER(%s)))
                ORDER BY n.created_at DESC
                """,
                (identifier, identifier),
            )
            for r in cur.fetchall():
                if r[7]:
                    continue
                if r[5] is None and r[1] != "trainer":
                    unread_count += 1
                notices.append({
                    "id": r[0], "author_type": r[1], "author_name": r[2],
                    "message": r[3], "created_at": r[4], "author_id": r[6],
                    "is_read": (r[5] is not None) or (r[1] == "trainer"),
                })
        elif role == "guest":
            trainers_arr = [t.lower() for t in (trainer_usernames or []) if t]
            if trainers_arr:
                cur.execute(
                    """
                    SELECT n.id, n.author_type, n.author_name, n.message, n.created_at, nr.id, n.author_id, nr.is_dismissed
                    FROM notices n
                    LEFT JOIN notice_reads nr ON nr.notice_id = n.id AND nr.user_type = 'student' AND nr.user_id = %s
                    WHERE n.created_at >= CURRENT_TIMESTAMP - INTERVAL '7 days'
                      AND (n.author_type = 'admin' OR (n.author_type = 'trainer' AND LOWER(n.author_id) = ANY(%s)))
                    ORDER BY n.created_at DESC
                    """,
                    (identifier, trainers_arr),
                )
            else:
                cur.execute(
                    """
                    SELECT n.id, n.author_type, n.author_name, n.message, n.created_at, nr.id, n.author_id, nr.is_dismissed
                    FROM notices n
                    LEFT JOIN notice_reads nr ON nr.notice_id = n.id AND nr.user_type = 'student' AND nr.user_id = %s
                    WHERE n.created_at >= CURRENT_TIMESTAMP - INTERVAL '7 days'
                      AND (n.author_type = 'admin' OR n.author_type = 'trainer')
                    ORDER BY n.created_at DESC
                    """,
                    (identifier,),
                )
            for r in cur.fetchall():
                if r[7]:
                    continue
                if r[5] is None:
                    unread_count += 1
                notices.append({
                    "id": r[0], "author_type": r[1], "author_name": r[2],
                    "message": r[3], "created_at": r[4], "author_id": r[6],
                    "is_read": r[5] is not None,
                })
    return {"unread_notices_count": unread_count, "all_notices": notices}
