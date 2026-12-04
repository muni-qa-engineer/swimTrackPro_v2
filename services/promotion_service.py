"""Cached PostgreSQL-backed promotion banner service."""

import time
from datetime import datetime
from core.cache import invalidate_cache
from core.db import get_db
from repositories.notice_repo import get_active_promotion as _repo_get_active_promotion


DEFAULT_PROMOTION = {
    "id": 1,
    "promo_key": "top_banner",
    "event_name": "Summer Swimming Camp 2026",
    "badge_text": "SUMMER CAMP",
    "message": "☀️ Summer Swimming Camp 2026 is LIVE! Enroll early & get 20% off coaching at your apartment pool in Hyderabad.",
    "cta_text": "Book Summer Camp",
    "cta_url": "/#plans",
    "banner_theme": "summer",
    "is_active": True,
    "promo_version_id": "promo_summer_camp_2026",
    "updated_at": "",
}


def _build_version_id(event_name, updated_ts):
    clean_name = "".join(c if c.isalnum() else "_" for c in str(event_name).lower()).strip("_")
    ts_str = str(int(updated_ts)) if updated_ts else str(int(time.time()))
    return f"promo_{clean_name}_{ts_str}"


def get_active_promotion():
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, promo_key, event_name, badge_text, message, cta_text, cta_url,
                       banner_theme, is_active, updated_at
                FROM promotions
                WHERE promo_key = 'top_banner'
                LIMIT 1
                """
            )
            row = cur.fetchone()
            if row:
                updated_ts = row[9].timestamp() if isinstance(row[9], datetime) else time.time()
                return {
                    "id": row[0],
                    "promo_key": row[1],
                    "event_name": row[2] or "",
                    "badge_text": row[3] or "SPECIAL OFFER",
                    "message": row[4] or "",
                    "cta_text": row[5] or "Explore Plans",
                    "cta_url": row[6] or "/#plans",
                    "banner_theme": row[7] or "ocean",
                    "is_active": bool(row[8]),
                    "updated_at": row[9].strftime("%Y-%m-%d %H:%M:%S") if isinstance(row[9], datetime) else str(row[9]),
                    "promo_version_id": _build_version_id(row[2], updated_ts),
                }
    except Exception:
        pass
    promo = _repo_get_active_promotion()
    return promo or dict(DEFAULT_PROMOTION)


def save_promotion(event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active):
    event_name = (event_name or "Special Event").strip()
    badge_text = (badge_text or "SPECIAL OFFER").strip().upper()
    message = (message or "").strip()
    cta_text = (cta_text or "Explore Plans").strip()
    cta_url = (cta_url or "/#plans").strip()
    banner_theme = (banner_theme or "ocean").strip().lower()
    is_active = bool(is_active)
    now = datetime.now()
    now_ts = time.time()

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO promotions (promo_key, event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active, updated_at)
            VALUES ('top_banner', %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (promo_key) DO UPDATE SET
                event_name = EXCLUDED.event_name,
                badge_text = EXCLUDED.badge_text,
                message = EXCLUDED.message,
                cta_text = EXCLUDED.cta_text,
                cta_url = EXCLUDED.cta_url,
                banner_theme = EXCLUDED.banner_theme,
                is_active = EXCLUDED.is_active,
                updated_at = EXCLUDED.updated_at
            """,
            (event_name, badge_text, message, cta_text, cta_url, banner_theme, is_active, now),
        )
        conn.commit()
    invalidate_cache("promotion:")

    return {
        "id": 1,
        "promo_key": "top_banner",
        "event_name": event_name,
        "badge_text": badge_text,
        "message": message,
        "cta_text": cta_text,
        "cta_url": cta_url,
        "banner_theme": banner_theme,
        "is_active": is_active,
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_ts": now_ts,
        "promo_version_id": _build_version_id(event_name, now_ts),
    }


def toggle_promotion_status(new_status=None):
    current = get_active_promotion()
    target_status = (not current.get("is_active", True)) if new_status is None else bool(new_status)
    return save_promotion(
        event_name=current.get("event_name"),
        badge_text=current.get("badge_text"),
        message=current.get("message"),
        cta_text=current.get("cta_text"),
        cta_url=current.get("cta_url"),
        banner_theme=current.get("banner_theme"),
        is_active=target_status,
    )
