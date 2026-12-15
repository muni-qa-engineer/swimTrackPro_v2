"""Visitor and funnel analytics repository (30-day event retention + permanent daily rollups)."""

from datetime import datetime, timedelta
import hashlib
import re
import threading
import time
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from core.db import get_db

VISITOR_RETENTION_DAYS = 30
_PURGE_COOLDOWN_SECONDS = 3600
_LAST_VISITOR_PURGE_AT = 0.0
_TABLES_LOCK = threading.Lock()
_TABLES_VERIFIED = False

_VALID_EVENT_TYPES = frozenset({
    "page_view",
    "page_leave",
    "cta_booking",
    "booking_submitted",
    "login_success",
})

_EXCLUDED_ROLES = frozenset({"admin", "trainer"})
_IGNORED_PREFIXES = ("/static/", "/api/", "/healthz", "/service-worker.js", "/robots.txt", "/sitemap.xml", "/favicon.ico")
_BOT_UA_RE = re.compile(
    r"(bot|crawl|spider|slurp|mediapartners|facebookexternalhit|whatsapp|telegrambot|"
    r"curl/|wget/|python-requests|python-urllib|httpx|aiohttp|postman|insomnia|"
    r"headlesschrome|lighthouse|uptimerobot|pingdom|statuscake|datadog)",
    re.IGNORECASE,
)


def _ensure_visitor_tables():
    global _TABLES_VERIFIED
    if _TABLES_VERIFIED:
        return
    with _TABLES_LOCK:
        if _TABLES_VERIFIED:
            return
        try:
            conn = get_db()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS visitor_events (
                        id SERIAL PRIMARY KEY,
                        visitor_id VARCHAR(64) NOT NULL,
                        visit_session_id VARCHAR(64) DEFAULT '',
                        event_type VARCHAR(30) NOT NULL,
                        path TEXT NOT NULL,
                        referrer_domain VARCHAR(120) DEFAULT 'direct',
                        utm_source VARCHAR(80) DEFAULT '',
                        device_type VARCHAR(20) DEFAULT 'desktop',
                        duration_sec INTEGER DEFAULT 0,
                        is_authenticated BOOLEAN DEFAULT FALSE,
                        account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
                        user_label VARCHAR(120) DEFAULT '',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS visitor_daily_stats (
                        stat_date DATE NOT NULL,
                        path TEXT NOT NULL,
                        total_views INTEGER DEFAULT 0,
                        unique_visitors INTEGER DEFAULT 0,
                        anon_views INTEGER DEFAULT 0,
                        logged_in_views INTEGER DEFAULT 0,
                        booking_opens INTEGER DEFAULT 0,
                        booking_submits INTEGER DEFAULT 0,
                        login_submits INTEGER DEFAULT 0,
                        total_duration_sec BIGINT DEFAULT 0,
                        leave_count INTEGER DEFAULT 0,
                        PRIMARY KEY (stat_date, path)
                    )
                    """
                )
                cur.execute("CREATE INDEX IF NOT EXISTS idx_visitor_events_created ON visitor_events(created_at DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_visitor_events_vid_created ON visitor_events(visitor_id, created_at DESC)")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_visitor_events_type_created ON visitor_events(event_type, created_at DESC)")
                conn.commit()
            _TABLES_VERIFIED = True
        except Exception:
            pass


def purge_expired_visitor_events(force=False):
    """Auto-delete raw visitor_events older than 30 days (throttled once per hour)."""
    global _LAST_VISITOR_PURGE_AT
    _ensure_visitor_tables()
    now = time.monotonic()
    if not force and (now - _LAST_VISITOR_PURGE_AT) < _PURGE_COOLDOWN_SECONDS:
        return 0
    _LAST_VISITOR_PURGE_AT = now
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM visitor_events WHERE created_at < CURRENT_TIMESTAMP - INTERVAL '30 days'"
            )
            deleted = cur.rowcount or 0
            conn.commit()
        return deleted
    except Exception:
        return 0


def is_bot_user_agent(user_agent):
    ua = str(user_agent or "").strip()
    if not ua:
        return False
    return bool(_BOT_UA_RE.search(ua))


def should_skip_tracking(role=None, path=None, user_agent=None):
    clean_role = str(role or "").strip().lower()
    if clean_role in _EXCLUDED_ROLES:
        return True
    if path:
        clean_p = str(path).strip().lower()
        if any(clean_p.startswith(pfx) for pfx in _IGNORED_PREFIXES):
            return True
    if user_agent and is_bot_user_agent(user_agent):
        return True
    return False


def sanitize_path(raw_path):
    p = str(raw_path or "/").strip().split("?", 1)[0].split("#", 1)[0]
    if not p.startswith("/"):
        p = "/" + p
    if len(p) > 1 and p.endswith("/"):
        p = p.rstrip("/")
    return p[:160] or "/"


def extract_referrer_domain(referrer="", utm_source="", current_host=""):
    utm = re.sub(r"[^a-zA-Z0-9._-]", "", str(utm_source or "").strip().lower())[:80]
    if utm:
        return utm
    ref = str(referrer or "").strip()
    if not ref:
        return "direct"
    try:
        netloc = urlparse(ref).netloc.lower().split(":")[0]
        if netloc.startswith("www."):
            netloc = netloc[4:]
        cur_h = str(current_host or "").lower().split(":")[0]
        if cur_h.startswith("www."):
            cur_h = cur_h[4:]
        if not netloc or (cur_h and netloc == cur_h) or "swimtrackpro" in netloc or netloc in ("localhost", "127.0.0.1"):
            return "direct"
        return netloc[:120]
    except Exception:
        return "direct"


def detect_device_type(user_agent):
    ua = str(user_agent or "").lower()
    if not ua:
        return "desktop"
    if any(tok in ua for tok in ("ipad", "tablet", "kindle", "silk")) or ("android" in ua and "mobile" not in ua):
        return "tablet"
    if any(tok in ua for tok in ("iphone", "ipod", "android", "mobile", "blackberry", "opera mini", "iemobile")):
        return "mobile"
    return "desktop"


def resolve_visitor_id(cookie_or_client_vid="", ip_addr="", user_agent=""):
    clean_vid = re.sub(r"[^a-zA-Z0-9_-]", "", str(cookie_or_client_vid or "").strip())
    if len(clean_vid) >= 8:
        return clean_vid[:64]
    today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    raw = f"{ip_addr or '0.0.0.0'}|{user_agent or ''}|{today_str}|stp_vid_v1"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
    return f"anon_{digest}"


def _ist_today():
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def record_event(
    *,
    visitor_id,
    event_type,
    path="/",
    visit_session_id="",
    referrer_domain="direct",
    utm_source="",
    device_type="desktop",
    duration_sec=0,
    is_authenticated=False,
    account_id=None,
    user_label="",
    role=None,
    user_agent=None,
):
    """Persist a visitor/funnel event and update permanent daily rollup stats."""
    if event_type not in _VALID_EVENT_TYPES:
        return False
    clean_path = sanitize_path(path)
    # Allow explicit server conversions (/book, /login) even if raw path isn't a GET page
    check_path = None if event_type in ("booking_submitted", "login_success") else clean_path
    if should_skip_tracking(role=role, path=check_path, user_agent=user_agent):
        return False

    _ensure_visitor_tables()
    purge_expired_visitor_events(force=False)

    vid = str(visitor_id or "anon_unknown")[:64]
    vsid = re.sub(r"[^a-zA-Z0-9_-]", "", str(visit_session_id or ""))[:64]
    ref_dom = str(referrer_domain or "direct")[:120] or "direct"
    utm = str(utm_source or "")[:80]
    dev = str(device_type or "desktop")[:20]
    if dev not in ("mobile", "tablet", "desktop"):
        dev = "desktop"
    dur = max(0, min(int(duration_sec or 0), 7200))
    label = str(user_label or "")[:120]
    today_date = _ist_today()

    conn = get_db()
    with conn.cursor() as cur:
        if event_type == "page_leave":
            # Update the most recent page_view for this visitor/tab/path if present, otherwise store leave event
            cur.execute(
                """
                UPDATE visitor_events
                SET duration_sec = GREATEST(duration_sec, %s)
                WHERE id = (
                    SELECT id FROM visitor_events
                    WHERE visitor_id = %s
                      AND event_type = 'page_view'
                      AND path = %s
                      AND (%s = '' OR visit_session_id = %s)
                      AND created_at >= CURRENT_TIMESTAMP - INTERVAL '6 hours'
                    ORDER BY created_at DESC
                    LIMIT 1
                )
                """,
                (dur, vid, clean_path, vsid, vsid),
            )
            if (cur.rowcount or 0) == 0:
                cur.execute(
                    """
                    INSERT INTO visitor_events (
                        visitor_id, visit_session_id, event_type, path, referrer_domain,
                        utm_source, device_type, duration_sec, is_authenticated, account_id, user_label
                    ) VALUES (%s, %s, 'page_leave', %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (vid, vsid, clean_path, ref_dom, utm, dev, dur, bool(is_authenticated), account_id, label),
                )
            cur.execute(
                """
                INSERT INTO visitor_daily_stats (stat_date, path, total_duration_sec, leave_count)
                VALUES (%s, %s, %s, 1)
                ON CONFLICT (stat_date, path) DO UPDATE SET
                    total_duration_sec = visitor_daily_stats.total_duration_sec + EXCLUDED.total_duration_sec,
                    leave_count = visitor_daily_stats.leave_count + 1
                """,
                (today_date, clean_path, dur),
            )
            conn.commit()
            return True

        is_unique_today = 0
        if event_type == "page_view":
            cur.execute(
                """
                SELECT 1 FROM visitor_events
                WHERE visitor_id = %s
                  AND path = %s
                  AND event_type = 'page_view'
                  AND (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date = %s
                LIMIT 1
                """,
                (vid, clean_path, today_date),
            )
            if cur.fetchone() is None:
                is_unique_today = 1

        cur.execute(
            """
            INSERT INTO visitor_events (
                visitor_id, visit_session_id, event_type, path, referrer_domain,
                utm_source, device_type, duration_sec, is_authenticated, account_id, user_label
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (vid, vsid, event_type, clean_path, ref_dom, utm, dev, dur, bool(is_authenticated), account_id, label),
        )

        views_inc = 1 if event_type == "page_view" else 0
        anon_inc = 1 if (event_type == "page_view" and not is_authenticated) else 0
        auth_inc = 1 if (event_type == "page_view" and is_authenticated) else 0
        open_inc = 1 if event_type == "cta_booking" else 0
        book_inc = 1 if event_type == "booking_submitted" else 0
        login_inc = 1 if event_type == "login_success" else 0

        cur.execute(
            """
            INSERT INTO visitor_daily_stats (
                stat_date, path, total_views, unique_visitors, anon_views,
                logged_in_views, booking_opens, booking_submits, login_submits
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (stat_date, path) DO UPDATE SET
                total_views = visitor_daily_stats.total_views + EXCLUDED.total_views,
                unique_visitors = visitor_daily_stats.unique_visitors + EXCLUDED.unique_visitors,
                anon_views = visitor_daily_stats.anon_views + EXCLUDED.anon_views,
                logged_in_views = visitor_daily_stats.logged_in_views + EXCLUDED.logged_in_views,
                booking_opens = visitor_daily_stats.booking_opens + EXCLUDED.booking_opens,
                booking_submits = visitor_daily_stats.booking_submits + EXCLUDED.booking_submits,
                login_submits = visitor_daily_stats.login_submits + EXCLUDED.login_submits
            """,
            (today_date, clean_path, views_inc, is_unique_today, anon_inc, auth_inc, open_inc, book_inc, login_inc),
        )
        conn.commit()
    return True


def _empty_summary():
    return {
        "retention_days": VISITOR_RETENTION_DAYS,
        "active_now": 0,
        "today": {
            "views": 0,
            "unique_visitors": 0,
            "anon_views": 0,
            "logged_in_views": 0,
            "booking_opens": 0,
            "booking_submits": 0,
            "login_submits": 0,
            "avg_duration_sec": 0,
            "conversion_rate": 0.0,
        },
        "last_7d": {
            "views": 0,
            "unique_visitors": 0,
            "booking_opens": 0,
            "booking_submits": 0,
            "avg_duration_sec": 0,
            "conversion_rate": 0.0,
        },
        "last_30d": {
            "views": 0,
            "unique_visitors": 0,
            "booking_opens": 0,
            "booking_submits": 0,
            "login_submits": 0,
            "avg_duration_sec": 0,
            "conversion_rate": 0.0,
            "bounce_rate": 0.0,
        },
        "daily_series": [],
        "top_pages": [],
        "traffic_sources": [],
        "device_breakdown": {"mobile": 0, "desktop": 0, "tablet": 0},
        "recent_visitors": [],
    }


def get_visitor_analytics_summary():
    """Fetch visitor KPIs, funnel counts, top pages, sources, devices, and recent journeys."""
    _ensure_visitor_tables()
    purge_expired_visitor_events(force=False)
    summary = _empty_summary()

    try:
        today_date = _ist_today()
        d7_start = today_date - timedelta(days=6)
        d14_start = today_date - timedelta(days=13)
        d30_start = today_date - timedelta(days=29)

        conn = get_db()
        with conn.cursor() as cur:
            # 1. Active now (distinct visitors in last 5 minutes)
            cur.execute(
                """
                SELECT COUNT(DISTINCT visitor_id)
                FROM visitor_events
                WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '5 minutes'
                """
            )
            summary["active_now"] = int((cur.fetchone() or [0])[0] or 0)

            # 2. Permanent daily rollups for Today / 7d / 30d + 14-day series
            cur.execute(
                """
                SELECT
                    stat_date,
                    COALESCE(SUM(total_views), 0),
                    COALESCE(SUM(anon_views), 0),
                    COALESCE(SUM(logged_in_views), 0),
                    COALESCE(SUM(booking_opens), 0),
                    COALESCE(SUM(booking_submits), 0),
                    COALESCE(SUM(login_submits), 0),
                    COALESCE(SUM(total_duration_sec), 0),
                    COALESCE(SUM(leave_count), 0),
                    COALESCE(SUM(unique_visitors), 0)
                FROM visitor_daily_stats
                WHERE stat_date >= %s
                GROUP BY stat_date
                ORDER BY stat_date ASC
                """,
                (d30_start,),
            )
            daily_rows = cur.fetchall()

            by_date = {}
            t_dur, t_leaves = 0, 0
            d7_dur, d7_leaves = 0, 0
            d30_dur, d30_leaves = 0, 0

            for r in daily_rows:
                sdate = r[0]
                views, anon_v, auth_v, b_open, b_sub, l_sub, dur_s, leaves, uniq_sum = [int(x or 0) for x in r[1:]]
                by_date[sdate] = {
                    "views": views,
                    "unique_visitors": uniq_sum,
                    "bookings": b_sub,
                }
                if sdate == today_date:
                    summary["today"]["views"] += views
                    summary["today"]["anon_views"] += anon_v
                    summary["today"]["logged_in_views"] += auth_v
                    summary["today"]["booking_opens"] += b_open
                    summary["today"]["booking_submits"] += b_sub
                    summary["today"]["login_submits"] += l_sub
                    t_dur += dur_s
                    t_leaves += leaves
                if sdate >= d7_start:
                    summary["last_7d"]["views"] += views
                    summary["last_7d"]["booking_opens"] += b_open
                    summary["last_7d"]["booking_submits"] += b_sub
                    d7_dur += dur_s
                    d7_leaves += leaves
                summary["last_30d"]["views"] += views
                summary["last_30d"]["booking_opens"] += b_open
                summary["last_30d"]["booking_submits"] += b_sub
                summary["last_30d"]["login_submits"] += l_sub
                d30_dur += dur_s
                d30_leaves += leaves

            # Distinct unique visitors directly from 30d event log for accurate cross-page deduplication
            cur.execute(
                """
                SELECT
                    COUNT(DISTINCT CASE WHEN (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date = %s THEN visitor_id END),
                    COUNT(DISTINCT CASE WHEN (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date >= %s THEN visitor_id END),
                    COUNT(DISTINCT visitor_id)
                FROM visitor_events
                WHERE (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date >= %s
                """,
                (today_date, d7_start, d30_start),
            )
            u_row = cur.fetchone() or (0, 0, 0)
            summary["today"]["unique_visitors"] = int(u_row[0] or 0)
            summary["last_7d"]["unique_visitors"] = int(u_row[1] or 0)
            summary["last_30d"]["unique_visitors"] = int(u_row[2] or 0)

            summary["today"]["avg_duration_sec"] = int(round(t_dur / t_leaves)) if t_leaves > 0 else 0
            summary["last_7d"]["avg_duration_sec"] = int(round(d7_dur / d7_leaves)) if d7_leaves > 0 else 0
            summary["last_30d"]["avg_duration_sec"] = int(round(d30_dur / d30_leaves)) if d30_leaves > 0 else 0

            for bucket_key in ("today", "last_7d", "last_30d"):
                uv = summary[bucket_key]["unique_visitors"]
                bs = summary[bucket_key]["booking_submits"]
                summary[bucket_key]["conversion_rate"] = round((bs / uv) * 100.0, 1) if uv > 0 else 0.0

            # Single-page bounce rate across 30d sessions
            cur.execute(
                """
                WITH sess_pages AS (
                    SELECT
                        visitor_id,
                        COALESCE(NULLIF(visit_session_id, ''), (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date::text) AS sid,
                        COUNT(*) FILTER (WHERE event_type = 'page_view') AS pv_cnt,
                        MAX(CASE WHEN event_type IN ('cta_booking', 'booking_submitted', 'login_success') THEN 1 ELSE 0 END) AS engaged
                    FROM visitor_events
                    WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '30 days'
                    GROUP BY 1, 2
                )
                SELECT
                    COUNT(*) FILTER (WHERE pv_cnt > 0) AS total_sessions,
                    COUNT(*) FILTER (WHERE pv_cnt = 1 AND engaged = 0) AS bounced_sessions
                FROM sess_pages
                """
            )
            b_row = cur.fetchone() or (0, 0)
            tot_s, bounced_s = int(b_row[0] or 0), int(b_row[1] or 0)
            summary["last_30d"]["bounce_rate"] = round((bounced_s / tot_s) * 100.0, 1) if tot_s > 0 else 0.0

            # 14-day chart series
            series = []
            for offset in range(13, -1, -1):
                d_cur = today_date - timedelta(days=offset)
                vals = by_date.get(d_cur, {"views": 0, "unique_visitors": 0, "bookings": 0})
                series.append({
                    "date": d_cur.strftime("%Y-%m-%d"),
                    "label": d_cur.strftime("%d %b"),
                    "views": vals["views"],
                    "unique_visitors": vals["unique_visitors"],
                    "bookings": vals["bookings"],
                })
            summary["daily_series"] = series

            # Top pages (30d)
            cur.execute(
                """
                SELECT
                    path,
                    COALESCE(SUM(total_views), 0) AS views,
                    COALESCE(SUM(unique_visitors), 0) AS uniq_views,
                    COALESCE(SUM(total_duration_sec), 0) AS dur_sec,
                    COALESCE(SUM(leave_count), 0) AS leaves,
                    COALESCE(SUM(booking_submits), 0) AS bookings
                FROM visitor_daily_stats
                WHERE stat_date >= %s AND total_views > 0
                GROUP BY path
                ORDER BY views DESC, path ASC
                LIMIT 8
                """,
                (d30_start,),
            )
            summary["top_pages"] = [
                {
                    "path": r[0],
                    "views": int(r[1] or 0),
                    "unique_visitors": int(r[2] or 0),
                    "avg_duration_sec": int(round(int(r[3] or 0) / int(r[4] or 1))) if int(r[4] or 0) > 0 else 0,
                    "booking_submits": int(r[5] or 0),
                }
                for r in cur.fetchall()
            ]

            # Traffic sources (30d page_views)
            cur.execute(
                """
                SELECT
                    COALESCE(NULLIF(referrer_domain, ''), 'direct') AS src,
                    COUNT(*) FILTER (WHERE event_type = 'page_view') AS visits,
                    COUNT(DISTINCT visitor_id) AS uniq_v,
                    COUNT(*) FILTER (WHERE event_type = 'booking_submitted') AS bookings
                FROM visitor_events
                WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '30 days'
                GROUP BY 1
                ORDER BY visits DESC, uniq_v DESC
                LIMIT 8
                """
            )
            summary["traffic_sources"] = [
                {
                    "source": r[0],
                    "visits": int(r[1] or 0),
                    "unique_visitors": int(r[2] or 0),
                    "bookings": int(r[3] or 0),
                }
                for r in cur.fetchall()
                if int(r[1] or 0) > 0 or int(r[3] or 0) > 0
            ]

            # Device breakdown (30d page_views)
            cur.execute(
                """
                SELECT COALESCE(NULLIF(device_type, ''), 'desktop'), COUNT(*)
                FROM visitor_events
                WHERE event_type = 'page_view'
                  AND created_at >= CURRENT_TIMESTAMP - INTERVAL '30 days'
                GROUP BY 1
                """
            )
            for dev_name, cnt in cur.fetchall():
                key = str(dev_name or "desktop").lower()
                if key in summary["device_breakdown"]:
                    summary["device_breakdown"][key] = int(cnt or 0)

            # Recent visitor journeys (last 25 grouped visitor/tab sessions)
            cur.execute(
                """
                SELECT
                    visitor_id,
                    COALESCE(NULLIF(visit_session_id, ''), (created_at::timestamptz AT TIME ZONE 'Asia/Kolkata')::date::text) AS sid,
                    MAX(user_label) AS user_label,
                    BOOL_OR(is_authenticated) AS is_auth,
                    MAX(device_type) AS device_type,
                    (ARRAY_AGG(referrer_domain ORDER BY created_at ASC))[1] AS source_domain,
                    (ARRAY_AGG(path ORDER BY created_at ASC))[1] AS entry_path,
                    (ARRAY_AGG(path ORDER BY created_at DESC))[1] AS last_path,
                    COUNT(*) FILTER (WHERE event_type = 'page_view') AS pages_count,
                    COALESCE(SUM(duration_sec), 0) AS total_dur,
                    BOOL_OR(event_type = 'booking_submitted') AS booked,
                    BOOL_OR(event_type = 'login_success') AS logged_in,
                    BOOL_OR(event_type = 'cta_booking') AS opened_cta,
                    MAX(created_at::timestamptz AT TIME ZONE 'Asia/Kolkata') AS last_seen_ist
                FROM visitor_events
                WHERE created_at >= CURRENT_TIMESTAMP - INTERVAL '30 days'
                GROUP BY 1, 2
                ORDER BY MAX(created_at) DESC
                LIMIT 25
                """
            )
            for r in cur.fetchall():
                last_seen_dt = r[13]
                last_seen_ist = last_seen_dt.strftime("%d %b, %I:%M %p") if last_seen_dt else "--"

                if r[10]:
                    outcome = "Booked"
                elif r[11]:
                    outcome = "Logged In"
                elif r[12]:
                    outcome = "Opened Book"
                else:
                    outcome = "Browsed"

                vid_short = str(r[0] or "")[-6:].upper()
                display_who = (r[2] or "").strip() or f"Visitor #{vid_short}"
                summary["recent_visitors"].append({
                    "visitor_label": display_who,
                    "is_authenticated": bool(r[3]),
                    "device_type": (r[4] or "desktop").title(),
                    "source": r[5] or "direct",
                    "entry_path": r[6] or "/",
                    "last_path": r[7] or "/",
                    "pages_count": max(1, int(r[8] or 0)),
                    "duration_sec": int(r[9] or 0),
                    "outcome": outcome,
                    "last_seen": last_seen_ist,
                })
    except Exception as exc:
        print("Visitor analytics summary warning:", exc)

    return summary


def record_request_event(event_type, path="/", account_id=None, user_label="", role_override=None):
    """Best-effort server-side visitor conversion helper bound to active Flask request."""
    try:
        from flask import has_request_context, request, session
        if not has_request_context():
            return False
        role = role_override if role_override is not None else session.get("role")
        ua = request.headers.get("User-Agent", "")
        vid = resolve_visitor_id(request.cookies.get("stp_vid", ""), request.remote_addr or "", ua)
        ref_dom = extract_referrer_domain(request.referrer or "", "", request.host or "")
        dev = detect_device_type(ua)
        is_auth = bool(session.get("user_name")) or (account_id is not None)
        resolved_acc_id = account_id if account_id is not None else session.get("account_id")
        resolved_label = user_label or session.get("user_name") or ""
        return record_event(
            visitor_id=vid,
            event_type=event_type,
            path=path,
            referrer_domain=ref_dom,
            device_type=dev,
            is_authenticated=is_auth,
            account_id=resolved_acc_id,
            user_label=resolved_label,
            role=role,
            user_agent=ua,
        )
    except Exception as exc:
        print("Visitor conversion logging warning:", exc)
        return False
