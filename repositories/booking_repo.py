"""Normalized booking repository using targeted SQL JOINs, indexes, and zero full-table scans."""

import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.db import get_db
from core.security import clean_phone
from services.booking_engine import generate_recurring_dates
from services.package_tier_service import get_package_tier_info

_BASE_JOIN_SQL = """
SELECT
    b.id, b.booking_code, b.account_id, b.student_id, b.location_id,
    b.trainer_username, b.created_by, b.start_date, b.end_date, b.package,
    b.selected_days, b.location_snapshot, b.session_time, b.persons, b.fee,
    b.payment_status, b.lifecycle_status, b.attended_sessions, b.calendar_dates_override,
    b.is_force_completed, b.force_completed_classes, b.delete_requested,
    b.delete_requested_at, b.delete_requested_by, b.payment_reminder_sent,
    b.payment_reminder_sent_at, b.pause_start_date, b.pause_end_date, b.auto_resume_date,
    b.pause_reason, b.pause_other_reason, b.pause_count, b.paused_days,
    b.allocated_pause_days, b.used_pause_days, b.remaining_classes_at_pause,
    b.pause_requested_on, b.pause_requested_by, b.pause_approved_by, b.pause_approved_on,
    b.pause_rejected_by, b.pause_rejected_on, b.rejection_reason, b.resume_type,
    b.original_end_date, b.last_status_change, b.created_at,
    COALESCE(b.payment_proof_url, '') AS payment_proof_url,
    COALESCE(b.feedback_prompt_count, 0) AS feedback_prompt_count,
    b.feedback_prompt_last_at,
    (b.feedback_prompt_last_at IS NULL OR b.feedback_prompt_last_at <= CURRENT_TIMESTAMP - INTERVAL '48 hours') AS feedback_prompt_cooldown_ok,
    a.phone AS owner_phone, a.owner_name, a.email AS owner_email, a.id_number AS owner_id_number,
    s.student_name, s.skill_level,
    COALESCE(t.name, b.trainer_username, 'Coach') AS trainer_name
FROM bookings b
JOIN accounts a ON a.id = b.account_id
JOIN students s ON s.id = b.student_id
LEFT JOIN trainers t ON LOWER(t.username) = LOWER(b.trainer_username)
"""

_AUTO_RESUME_LOCK = threading.Lock()
_LAST_AUTO_RESUME_TS = 0.0
_PROOF_COL_CHECKED = False


def _ensure_payment_proof_column():
    global _PROOF_COL_CHECKED
    if _PROOF_COL_CHECKED:
        return
    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_proof_url TEXT DEFAULT ''")
            cur.execute("ALTER TABLE bookings ADD COLUMN IF NOT EXISTS feedback_prompt_count INTEGER DEFAULT 0")
            cur.execute("ALTER TABLE bookings ADD COLUMN IF NOT EXISTS feedback_prompt_last_at TIMESTAMP")
            conn.commit()
        _PROOF_COL_CHECKED = True
    except Exception:
        pass


def _fmt_date(val):
    if val is None:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    return str(val)[:10]


def _legacy_status_label(payment_status, lifecycle_status=None):
    ps = (payment_status or "").lower()
    if ps == "unconfirmed":
        return "unconfirmed"
    if ps == "paid":
        return "Paid"
    if ps == "pending_verification":
        return "Pending Verification"
    return "Not Paid"


def _legacy_payment_request(payment_status):
    ps = (payment_status or "").lower()
    if ps == "unconfirmed" or not ps:
        return "unconfirmed"
    if ps == "paid":
        return "paid"
    if ps == "pending_verification":
        return "Paid"
    if ps == "pay_later":
        return "pay_later"
    return "Not Paid"


def _hydrate_rows(cur, raw_rows):
    if not raw_rows:
        return []
    cols = [d[0] for d in cur.description]
    raw_dicts = [dict(zip(cols, r)) for r in raw_rows]
    booking_ids = [d["id"] for d in raw_dicts]

    # Fetch credits & makeup requests ONLY for the returned bookings
    cur.execute(
        """
        SELECT id, booking_id, original_date, status, created_at, used_at, notes
        FROM makeup_credits
        WHERE booking_id = ANY(%s)
        ORDER BY original_date ASC
        """,
        (booking_ids,),
    )
    credits_by_b = {}
    for row in cur.fetchall():
        credits_by_b.setdefault(str(row[1]), []).append(row)

    cur.execute(
        """
        SELECT id, credit_id, booking_id, original_date, requested_date, status, decision_notes
        FROM makeup_requests
        WHERE booking_id = ANY(%s)
        ORDER BY requested_date ASC
        """,
        (booking_ids,),
    )
    requests_by_b = {}
    for row in cur.fetchall():
        requests_by_b.setdefault(str(row[2]), []).append({
            "id": row[0],
            "credit_id": row[1],
            "booking_id": row[2],
            "original_date": _fmt_date(row[3]),
            "requested_date": _fmt_date(row[4]),
            "status": row[5],
            "decision_notes": row[6] or "",
        })

    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    today_str = ist_now.strftime("%Y-%m-%d")

    enriched = []
    for r in raw_dicts:
        bid = str(r["id"])
        b_credits = credits_by_b.get(bid, [])
        skipped_dates = {_fmt_date(c[2]) for c in b_credits}
        b_reqs = requests_by_b.get(bid, [])

        start_str = _fmt_date(r["start_date"])
        end_str = _fmt_date(r["end_date"])
        cal_override = (r.get("calendar_dates_override") or "").strip()
        if cal_override:
            calendar_dates = [d.strip() for d in cal_override.split(",") if d.strip()]
        else:
            calendar_dates = generate_recurring_dates(start_str, end_str, r.get("selected_days") or "")

        attended_raw = (r.get("attended_sessions") or "").strip()
        attended_set = {d.strip() for d in attended_raw.split(",") if d.strip()}

        approved_makeup_dates = sorted({
            req["requested_date"]
            for req in b_reqs
            if str(req.get("status", "")).lower() == "approved" and req.get("requested_date")
        })
        effective_calendar_dates = list(calendar_dates)
        for m_date in approved_makeup_dates:
            if m_date not in effective_calendar_dates:
                effective_calendar_dates.append(m_date)
        effective_calendar_dates.sort()

        total_classes = len(calendar_dates)
        completed_classes = 0
        booking_time_str = (r.get("session_time") or "06:00 AM").strip()
        is_completed = False

        pause_start_str = _fmt_date(r.get("pause_start_date"))
        was_paused = int(r.get("pause_count") or 0) > 0 or bool(r.get("resume_type"))
        try:
            for cdate in effective_calendar_dates:
                if cdate in skipped_dates:
                    continue
                class_dt = datetime.strptime(f"{cdate} {booking_time_str}", "%Y-%m-%d %I:%M %p")
                class_end = class_dt + timedelta(hours=1)
                if cdate < today_str:
                    # After a package is paused/resumed, dates on/after pause_start require Coach attendance confirmation
                    if was_paused and pause_start_str and cdate >= pause_start_str:
                        if cdate in attended_set:
                            completed_classes += 1
                    else:
                        completed_classes += 1
                elif cdate == today_str:
                    if cdate in attended_set or (not attended_raw and not was_paused and ist_now >= class_end):
                        completed_classes += 1

            unredeemed_skips = max(len(skipped_dates) - len(approved_makeup_dates), 0)
            remaining_classes = max(total_classes - completed_classes - unredeemed_skips, 0)
            is_expired = bool(r["end_date"] and r["end_date"] < ist_now.date())
            ls = (r.get("lifecycle_status") or "booked").lower()
            if ls not in ("paused", "pause_pending"):
                if r.get("is_force_completed") or ls == "completed":
                    is_completed = True
                    if r.get("force_completed_classes") is not None:
                        completed_classes = int(r["force_completed_classes"])
                        remaining_classes = 0
                elif total_classes > 0 and (completed_classes + unredeemed_skips) >= total_classes:
                    is_completed = True
                elif is_expired:
                    is_completed = True
        except Exception:
            completed_classes = 0
            remaining_classes = total_classes

        ls = (r.get("lifecycle_status") or "booked").lower()
        if ls == "paused":
            remaining_classes = r.get("remaining_classes_at_pause") or 0
            total_classes = completed_classes + remaining_classes
            is_completed = False

        pause_status_ui = (
            "Paused" if ls == "paused" else ("Approval Pending" if ls == "pause_pending" else "ACTIVE")
        )
        pkg_status_ui = (
            "COMPLETED" if (is_completed or ls == "completed") else ("PAUSED" if ls == "paused" else "ACTIVE")
        )

        used_credits = sum(1 for c in b_credits if str(c[3]).lower() == "used")
        avail_credits = sum(1 for c in b_credits if str(c[3]).lower() == "available")
        credit_expired = is_completed or bool(r["end_date"] and r["end_date"] < ist_now.date())
        raw_available_credits = [
            {"id": c[0], "original_date": _fmt_date(c[2]), "status": c[3], "created_at": c[4], "notes": c[6] or ""}
            for c in b_credits if str(c[3]).lower() == "available"
        ]
        if credit_expired:
            available_credits_list = []
            expired_credits_list = raw_available_credits + [
                {"id": c[0], "original_date": _fmt_date(c[2]), "status": c[3], "created_at": c[4], "notes": c[6] or ""}
                for c in b_credits if str(c[3]).lower() == "expired"
            ]
        else:
            available_credits_list = raw_available_credits
            expired_credits_list = [
                {"id": c[0], "original_date": _fmt_date(c[2]), "status": c[3], "created_at": c[4], "notes": c[6] or ""}
                for c in b_credits if str(c[3]).lower() == "expired"
            ]

        pending_reqs = [req for req in b_reqs if str(req.get("status", "")).lower() == "pending"]
        req_credit_ids = {req.get("credit_id") for req in b_reqs if str(req.get("status", "")).lower() in ("pending", "approved")}
        redeemable_credits = [c for c in available_credits_list if c["id"] not in req_credit_ids]

        pkg_tier = get_package_tier_info(r.get("package"))
        alloc_pause = int(r.get("allocated_pause_days") or pkg_tier.get("pause_days") or 0)
        used_pause = int(r.get("used_pause_days") or 0)
        avail_pause = max(0, alloc_pause - used_pause)
        total_skips_allowed = int(pkg_tier.get("total_skips") or 0)
        skip_remaining = max(0, total_skips_allowed - len(b_credits))
        used_makeup_dates = list(approved_makeup_dates)

        enriched.append({
            "id": bid,
            "booking_code": r.get("booking_code") or "",
            "account_id": r.get("account_id"),
            "student_id": r.get("student_id"),
            "location_id": r.get("location_id"),
            "student": r.get("student_name") or "",
            "owner_name": r.get("owner_name") or "",
            "owner_phone": r.get("owner_phone") or "",
            "email": r.get("owner_email") or "",
            "owner_id_number": r.get("owner_id_number") or "",
            "created_by": r.get("created_by") or r.get("owner_name") or "",
            "trainer_username": r.get("trainer_username") or "asdf",
            "trainer_name": r.get("trainer_name") or "Coach",
            "start_date": start_str,
            "end_date": end_str,
            "package": r.get("package") or "Single",
            "selected_days": r.get("selected_days") or "",
            "location": r.get("location_snapshot") or "",
            "time": booking_time_str,
            "persons": int(r.get("persons") or 1),
            "fee": int(r.get("fee") or 0),
            "payment_status": r.get("payment_status") or "unconfirmed",
            "lifecycle_status": ls,
            "status": _legacy_status_label(r.get("payment_status"), "completed" if is_completed else ls),
            "payment_request": _legacy_payment_request(r.get("payment_status")),
            "package_status": pkg_status_ui,
            "pause_status": pause_status_ui,
            "attended_sessions": attended_raw,
            "calendar_dates": effective_calendar_dates,
            "base_calendar_dates": calendar_dates,
            "calendar_dates_override": cal_override,
            "total_classes": total_classes,
            "completed_classes": completed_classes,
            "remaining_classes": remaining_classes,
            "is_completed": is_completed,
            "valid_until": end_str,
            "skip_eligible": (not is_completed) and (skip_remaining > 0),
            "total_skips_allowed": total_skips_allowed,
            "skip_remaining": skip_remaining,
            "is_monthly": bool(pkg_tier.get("is_monthly")),
            "is_long_term": bool(pkg_tier.get("is_long_term")),
            "available_credits_list": available_credits_list,
            "expired_credits_list": expired_credits_list,
            "available_makeup_credits_count": len(available_credits_list),
            "expired_makeup_credits_count": len(expired_credits_list),
            "used_makeup_dates": used_makeup_dates,
            "has_available_makeup_credit": len(redeemable_credits) > 0,
            "available_makeup_credit_id": str(redeemable_credits[0]["id"]) if redeemable_credits else "",
            "pending_request_id": str(pending_reqs[0]["id"]) if pending_reqs else "",
            "makeup_used": bool(used_makeup_dates and not redeemable_credits and not pending_reqs),
            "skipped_dates": sorted(skipped_dates),
            "makeup_credits": [
                {"id": c[0], "original_date": _fmt_date(c[2]), "status": ("expired" if credit_expired and str(c[3]).lower() == "available" else c[3]), "notes": c[6] or ""}
                for c in b_credits
            ],
            "makeup_requests": b_reqs,
            "make_up_count": avail_credits + used_credits,
            "make_up_used_count": used_credits,
            "delete_requested": bool(r.get("delete_requested")),
            "delete_requested_by": r.get("delete_requested_by") or "",
            "payment_reminder_sent": bool(r.get("payment_reminder_sent")),
            "pause_date": _fmt_date(r.get("pause_start_date")),
            "resume_date": _fmt_date(r.get("pause_end_date")),
            "pause_start_date": _fmt_date(r.get("pause_start_date")),
            "pause_end_date": _fmt_date(r.get("pause_end_date")),
            "auto_resume_date": _fmt_date(r.get("auto_resume_date")),
            "pause_reason": r.get("pause_reason") or "",
            "pause_other_reason": r.get("pause_other_reason") or "",
            "pause_count": int(r.get("pause_count") or 0),
            "paused_days": int(r.get("paused_days") or 0),
            "allocated_pause_days": alloc_pause,
            "used_pause_days": used_pause,
            "available_pause_days": avail_pause,
            "remaining_classes_at_pause": r.get("remaining_classes_at_pause"),
            "rejection_reason": r.get("rejection_reason") or "",
            "original_end_date": _fmt_date(r.get("original_end_date")),
            "is_force_completed": bool(r.get("is_force_completed")),
            "force_completed_classes": r.get("force_completed_classes"),
            "payment_proof_url": r.get("payment_proof_url") or "",
            "feedback_prompt_count": int(r.get("feedback_prompt_count") or 0),
            "feedback_prompt_last_at": r.get("feedback_prompt_last_at"),
            "feedback_prompt_cooldown_ok": bool(r.get("feedback_prompt_cooldown_ok", True)),
        })

    return sort_bookings_latest_active_first(enriched)


def sort_bookings_latest_active_first(bookings):
    def _key(b):
        is_completed = bool(b.get("is_completed", False))
        completed = int(b.get("completed_classes", 0) or 0)
        rem = int(b.get("remaining_classes", 0) or 0)
        st = str(b.get("status", "")).strip().lower()
        if not is_completed and (rem > 0 or b.get("package") == "Single") and (completed > 0 or st in ("active", "confirmed", "paid")):
            rank = 0
        elif not is_completed:
            rank = 1
        else:
            rank = 2
        try:
            ts = datetime.strptime(str(b.get("start_date") or "1970-01-01")[:10], "%Y-%m-%d").timestamp()
        except Exception:
            ts = 0.0
        return (rank, -ts, str(b.get("booking_code") or ""))

    return sorted(bookings, key=_key)


def get_booking_by_id(booking_id):
    _ensure_payment_proof_column()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(_BASE_JOIN_SQL + " WHERE b.id = %s OR b.booking_code = %s LIMIT 1", (str(booking_id), str(booking_id)))
        rows = cur.fetchall()
        items = _hydrate_rows(cur, rows)
        return items[0] if items else None


def list_bookings_for_guest(account_id=None, phone=None):
    _ensure_payment_proof_column()
    conn = get_db()
    with conn.cursor() as cur:
        if account_id:
            cur.execute(
                _BASE_JOIN_SQL + " WHERE b.account_id = %s AND b.payment_status != 'unconfirmed' ORDER BY b.start_date DESC",
                (account_id,),
            )
        else:
            clean_p = clean_phone(phone)
            cur.execute(
                _BASE_JOIN_SQL + " WHERE a.phone = %s AND b.payment_status != 'unconfirmed' ORDER BY b.start_date DESC",
                (clean_p,),
            )
        return _hydrate_rows(cur, cur.fetchall())


def list_bookings_for_trainer(trainer_username):
    _ensure_payment_proof_column()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            _BASE_JOIN_SQL + " WHERE LOWER(b.trainer_username) = LOWER(%s) AND b.payment_status != 'unconfirmed' ORDER BY b.start_date DESC",
            ((trainer_username or "").strip(),),
        )
        return _hydrate_rows(cur, cur.fetchall())


def list_bookings_for_admin():
    _ensure_payment_proof_column()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            _BASE_JOIN_SQL + " WHERE b.payment_status != 'unconfirmed' ORDER BY b.start_date DESC"
        )
        return _hydrate_rows(cur, cur.fetchall())


def has_used_demo(account_id=None, phone=None, student_name=None):
    clean_p = clean_phone(phone)
    clean_s = (student_name or "").strip().lower()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1
            FROM bookings b
            JOIN accounts a ON a.id = b.account_id
            JOIN students s ON s.id = b.student_id
            WHERE LOWER(b.package) = 'demo'
              AND b.lifecycle_status != 'cancelled'
              AND (
                  (%s IS NOT NULL AND b.account_id = %s)
                  OR (LENGTH(%s) = 10 AND a.phone = %s)
                  OR (LENGTH(%s) > 0 AND LOWER(TRIM(s.student_name)) = %s AND a.phone = %s)
              )
            LIMIT 1
            """,
            (account_id, account_id, clean_p, clean_p, clean_s, clean_s, clean_p),
        )
        return cur.fetchone() is not None


def check_slot_conflicts(trainer_username, start_date_str, end_date_str, selected_days, time_str, location_str, account_id=None, student_name="", exclude_booking_id=None):
    """Targeted conflict & doorstep co-swimmer check without loading unrelated bookings."""
    try:
        booking_time = datetime.strptime(time_str.split("-")[0].strip(), "%I:%M %p")
    except Exception:
        return {"duplicate_error": "Invalid time format.", "location_conflict": None, "group_swimmers": []}

    new_dates = set(generate_recurring_dates(start_date_str, end_date_str, selected_days))
    if not new_dates:
        return {"duplicate_error": None, "location_conflict": None, "group_swimmers": []}

    new_loc = (location_str or "").strip().lower()
    clean_student = (student_name or "").strip().lower()
    s_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    e_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()

    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT b.id, b.start_date, b.end_date, b.selected_days, b.session_time,
                   b.location_snapshot, b.account_id, b.trainer_username, s.student_name
            FROM bookings b
            JOIN students s ON s.id = b.student_id
            WHERE b.payment_status != 'unconfirmed'
              AND b.lifecycle_status NOT IN ('cancelled', 'completed')
              AND b.end_date >= %s
              AND b.start_date <= %s
              AND (LOWER(b.trainer_username) = LOWER(%s) OR (%s IS NOT NULL AND b.account_id = %s))
            """,
            (s_date, e_date, trainer_username or "", account_id, account_id),
        )
        rows = cur.fetchall()

    group_swimmers = set()
    for b_id, ex_s, ex_e, ex_days, ex_time_str, ex_loc, ex_acc, ex_trainer, ex_student in rows:
        if exclude_booking_id and str(b_id) == str(exclude_booking_id):
            continue
        if not ex_time_str:
            continue
        ex_dates = set(generate_recurring_dates(_fmt_date(ex_s), _fmt_date(ex_e), ex_days or ""))
        if not (new_dates & ex_dates):
            continue
        try:
            ex_time = datetime.strptime(ex_time_str.split("-")[0].strip(), "%I:%M %p")
        except Exception:
            continue
        if abs((booking_time - ex_time).total_seconds()) / 60 >= 60:
            continue

        # 1. Duplicate booking for same student & account
        if account_id and ex_acc == account_id and (ex_student or "").strip().lower() == clean_student:
            return {
                "duplicate_error": "Duplicate booking already exists for this swimmer and time slot.",
                "location_conflict": None,
                "group_swimmers": [],
            }

        # 2. Doorstep coach travel check (same pool = group swim; different pool = conflict)
        if (ex_trainer or "").strip().lower() == (trainer_username or "").strip().lower():
            ex_loc_l = (ex_loc or "").strip().lower()
            is_same_pool = new_loc and (ex_loc_l == new_loc or new_loc in ex_loc_l or ex_loc_l in new_loc)
            if not is_same_pool:
                suggested = (ex_time + timedelta(hours=1)).strftime("%I:%M %p")
                return {
                    "duplicate_error": None,
                    "location_conflict": f"Coach is already booked at another client location. Suggested slot: {suggested}",
                    "suggested_time": suggested,
                    "group_swimmers": [],
                }
            if ex_student and ex_student.strip().lower() != clean_student:
                group_swimmers.add(ex_student.strip())

    return {
        "duplicate_error": None,
        "location_conflict": None,
        "group_swimmers": sorted(group_swimmers),
    }


def auto_resume_expired_pauses(cooldown_seconds=60):
    """Run auto-resume at most once per minute using an indexed WHERE clause."""
    global _LAST_AUTO_RESUME_TS
    now = time.monotonic()
    with _AUTO_RESUME_LOCK:
        if (now - _LAST_AUTO_RESUME_TS) < cooldown_seconds:
            return 0
        _LAST_AUTO_RESUME_TS = now

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'active',
                used_pause_days = COALESCE(used_pause_days, 0) + COALESCE(paused_days, 0),
                pause_end_date = %s,
                remaining_classes_at_pause = NULL,
                resume_type = 'auto',
                last_status_change = CURRENT_TIMESTAMP
            WHERE lifecycle_status = 'paused'
              AND auto_resume_date IS NOT NULL
              AND auto_resume_date <= %s
            RETURNING id
            """,
            (today_ist, today_ist),
        )
        resumed = cur.fetchall()
        for (bid,) in resumed:
            cur.execute(
                """
                INSERT INTO package_pause_audit (booking_id, action, performed_by, resume_date, is_auto_resume, reason)
                VALUES (%s, 'auto_resumed', 'system', %s, TRUE, 'Auto-resume window reached')
                """,
                (bid, today_ist.strftime("%Y-%m-%d")),
            )
        if resumed:
            conn.commit()
        return len(resumed)
