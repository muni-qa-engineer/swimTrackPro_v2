"""API v1 Blueprint: health check, IST slot & conflict checks, client pool locations, and notices."""

from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo
from flask import Blueprint, flash, jsonify, redirect, request, session, url_for

from core.auth import login_required
from core.config import Config
from core.db import db_cursor
from core.responses import api_error, api_ok, get_payload
from core.security import clean_phone
from repositories import account_repo, booking_repo, notice_repo, trainer_repo
from services.booking_engine import generate_recurring_dates

api_v1_bp = Blueprint("api_v1", __name__)

_IST = ZoneInfo("Asia/Kolkata")
_DEFAULT_SLOTS = [
    "06:00 AM", "07:00 AM", "08:00 AM", "09:00 AM", "10:00 AM",
    "04:00 PM", "05:00 PM", "06:00 PM", "07:00 PM", "08:00 PM",
]


def get_notice_identity():
    """Return consistent (role, user_type_in_reads, identifier, trainer_usernames) for the active session."""
    role = session.get("role")
    if not role or "user_name" not in session:
        return None, None, None, []
    if role == "admin":
        return "admin", "admin", "admin", []
    if role == "trainer":
        ident = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
        return "trainer", "trainer", ident, []
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    ident = phone or (session.get("user_name") or "").strip().lower()
    trainer_usernames = []
    if phone:
        acc = account_repo.find_account_by_phone(phone)
        if acc:
            with db_cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT LOWER(trainer_username) FROM bookings WHERE account_id = %s AND trainer_username IS NOT NULL",
                    (acc["id"],),
                )
                trainer_usernames = [r[0] for r in cur.fetchall() if r[0]]
    return "guest", "student", ident, trainer_usernames


@api_v1_bp.route("/healthz", methods=["GET"])
@api_v1_bp.route("/api/v1/health", methods=["GET"])
def health_check():
    """Lightweight UptimeRobot / Render health probe executing SELECT 1."""
    try:
        with db_cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return jsonify({"status": "ok", "schema": Config.DB_SCHEMA}), 200
    except Exception as exc:
        return jsonify({"status": "error", "error": str(exc)}), 503


@api_v1_bp.route("/api/v1/slots/check-conflict", methods=["GET", "POST"])
def check_slot_conflict_api():
    """PII-safe coach travel conflict & duplicate swimmer booking check."""
    payload = get_payload()
    trainer_username = (payload.get("trainer_username") or "asdf").strip().lower()
    start_date = (payload.get("date") or payload.get("start_date") or "").strip()
    end_date = (payload.get("end_date") or start_date).strip()
    selected_days = (payload.get("selected_days") or "").strip()
    time_str = (payload.get("time") or "").strip()
    location_str = (payload.get("location") or "").strip()
    student_name = (payload.get("student") or "").strip()
    exclude_id = payload.get("exclude_booking_id")

    if not start_date or not time_str:
        return api_error("start_date and time are required.", 400)

    account_id = None
    phone = clean_phone(payload.get("phone") or session.get("guest_phone") or session.get("phone") or "")
    if phone:
        acc = account_repo.find_account_by_phone(phone)
        if acc:
            account_id = acc["id"]

    res = booking_repo.check_slot_conflicts(
        trainer_username=trainer_username,
        start_date_str=start_date,
        end_date_str=end_date,
        selected_days=selected_days,
        time_str=time_str,
        location_str=location_str,
        account_id=account_id,
        student_name=student_name,
        exclude_booking_id=exclude_id,
    )
    has_conflict = bool(res["duplicate_error"] or res["location_conflict"])
    return jsonify({
        "success": True,
        "has_conflict": has_conflict,
        "duplicate_error": res["duplicate_error"],
        "location_conflict": res["location_conflict"],
        "group_swimmers": res["group_swimmers"],
    })


@api_v1_bp.route("/api/v1/slots/available", methods=["GET"])
def available_slots_api():
    """Return IST time slots for a coach on a given date with doorstep travel-conflict status."""
    trainer_username = (request.args.get("trainer_username") or "asdf").strip().lower()
    date_str = (request.args.get("date") or datetime.now(_IST).strftime("%Y-%m-%d")).strip()
    location_str = (request.args.get("location") or "").strip().lower()

    trainer = trainer_repo.get_trainer_by_username(trainer_username)
    slots = list(_DEFAULT_SLOTS)
    if trainer and trainer.get("available_slots"):
        try:
            parsed = json.loads(trainer["available_slots"])
            if isinstance(parsed, list) and parsed:
                slots = [str(s).strip() for s in parsed if str(s).strip()]
        except Exception:
            pass

    now_ist = datetime.now(_IST).replace(tzinfo=None)
    today_str = now_ist.strftime("%Y-%m-%d")
    coach_bookings = booking_repo.list_bookings_for_trainer(trainer_username)

    result_slots = []
    for slot_label in slots:
        is_past = False
        try:
            slot_dt = datetime.strptime(f"{date_str} {slot_label.split('-')[0].strip()}", "%Y-%m-%d %I:%M %p")
            if date_str < today_str or (date_str == today_str and slot_dt <= now_ist):
                is_past = True
        except ValueError:
            pass

        available = not is_past
        reason = "Time already passed" if is_past else ""
        if available:
            try:
                t_req = datetime.strptime(slot_label.split("-")[0].strip(), "%I:%M %p")
            except ValueError:
                t_req = None
            for b in coach_bookings:
                if (b.get("lifecycle_status") or "").lower() in ("cancelled", "completed"):
                    continue
                b_dates = b.get("calendar_dates") or generate_recurring_dates(b.get("start_date", ""), b.get("end_date", ""), b.get("selected_days", ""))
                if date_str not in b_dates or not b.get("time") or not t_req:
                    continue
                try:
                    t_ex = datetime.strptime(b["time"].split("-")[0].strip(), "%I:%M %p")
                except ValueError:
                    continue
                if abs((t_req - t_ex).total_seconds()) / 60 < 60:
                    b_loc = (b.get("location") or "").strip().lower()
                    if location_str and b_loc != location_str:
                        available = False
                        reason = "Coach committed at another client location"
                        break
                    elif not location_str:
                        reason = f"Group slot available at {(b.get('location') or 'existing location')}"

        result_slots.append({
            "time": slot_label,
            "available": available,
            "reason": reason,
        })

    return api_ok({"date": date_str, "trainer_username": trainer_username, "slots": result_slots})


@api_v1_bp.route("/api/v1/locations", methods=["GET", "POST"])
@login_required
def client_locations_api():
    """Manage a client's saved Home / Apartment / Society pool locations."""
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        return api_ok([])

    if request.method == "GET":
        return api_ok(account_repo.get_locations_for_account(acc["id"]))

    payload = get_payload()
    address = (payload.get("address") or "").strip()
    label = (payload.get("label") or "Home / Society Pool").strip()
    lat = payload.get("latitude")
    lng = payload.get("longitude")
    if not address:
        return api_error("Pool address / society name is required.", 400)

    lat_val = float(lat) if lat not in (None, "") else None
    lng_val = float(lng) if lng not in (None, "") else None
    loc_rec = account_repo.ensure_client_location(acc["id"], address, label=label, latitude=lat_val, longitude=lng_val)
    return api_ok(loc_rec, message="Pool location saved.", status=201)


@api_v1_bp.route("/api/v1/locations/<int:loc_id>", methods=["DELETE"])
@login_required
def delete_client_location_api(loc_id):
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        return api_error("Account not found.", 404)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM client_locations WHERE id = %s AND account_id = %s", (loc_id, acc["id"]))
    return api_ok({"deleted": loc_id})


@api_v1_bp.route("/api/notices", methods=["GET", "POST"])
@api_v1_bp.route("/api/v1/notices", methods=["GET", "POST"])
@login_required
def notices_collection():
    role, _user_type, ident, trainer_usernames = get_notice_identity()

    if request.method == "GET":
        info = notice_repo.get_notices_for_user(role, ident, trainer_usernames=trainer_usernames)
        return jsonify({"success": True, **info})

    if role not in ("admin", "trainer"):
        return api_error("Unauthorized", 403)

    payload = get_payload()
    message = (payload.get("message") or "").strip()
    if not message:
        flash("Notice message cannot be empty.", "warning")
        return redirect(request.referrer or url_for("index"))

    author_type = "admin" if role == "admin" else "trainer"
    author_name = "Academy Admin" if role == "admin" else (session.get("user_name") or "Coach")
    author_id = "admin" if role == "admin" else (session.get("trainer_username") or ident)

    with db_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO notices (author_type, author_name, author_id, message) VALUES (%s, %s, %s, %s)",
            (author_type, author_name, author_id, message),
        )
    notice_repo.purge_expired_notices()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"success": True, "message": "Notice posted."})
    flash("Notice posted to notice board!", "success")
    return redirect(request.referrer or url_for("index"))


@api_v1_bp.route("/api/notices/mark-read", methods=["POST"])
@api_v1_bp.route("/api/v1/notices/mark-read", methods=["POST"])
@login_required
def mark_notices_read():
    role, user_type, ident, _ = get_notice_identity()
    if not role or role == "admin" or not ident:
        return jsonify({"success": True})

    payload = get_payload()
    notice_ids = payload.get("notice_ids") or []
    if isinstance(notice_ids, str):
        notice_ids = [int(x.strip()) for x in notice_ids.split(",") if x.strip().isdigit()]
    else:
        notice_ids = [int(x) for x in notice_ids if str(x).isdigit()]

    if notice_ids:
        with db_cursor(commit=True) as cur:
            for nid in notice_ids:
                cur.execute(
                    """
                    INSERT INTO notice_reads (notice_id, user_type, user_id, is_dismissed)
                    VALUES (%s, %s, %s, FALSE)
                    ON CONFLICT (notice_id, user_type, user_id) DO NOTHING
                    """,
                    (nid, user_type, ident),
                )
    return jsonify({"success": True})


@api_v1_bp.route("/api/notices/<int:notice_id>/delete", methods=["POST"])
@api_v1_bp.route("/api/v1/notices/<int:notice_id>/delete", methods=["POST"])
@login_required
def delete_notice(notice_id):
    role, _user_type, ident, _ = get_notice_identity()
    if role not in ("admin", "trainer"):
        return jsonify({"success": False, "error": "Unauthorized"}), 403

    with db_cursor(commit=True) as cur:
        if role == "admin":
            cur.execute("DELETE FROM notices WHERE id = %s", (notice_id,))
        else:
            cur.execute(
                "DELETE FROM notices WHERE id = %s AND author_type = 'trainer' AND LOWER(author_id) = LOWER(%s)",
                (notice_id, ident),
            )
            if cur.rowcount == 0:
                return jsonify({"success": False, "error": "Permission denied or notice not found."}), 403
    return jsonify({"success": True})


@api_v1_bp.route("/api/notices/<int:notice_id>/dismiss", methods=["POST"])
@api_v1_bp.route("/api/v1/notices/<int:notice_id>/dismiss", methods=["POST"])
@login_required
def dismiss_notice(notice_id):
    role, user_type, ident, _ = get_notice_identity()
    if not role or role == "admin" or not ident:
        return jsonify({"success": True})

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO notice_reads (notice_id, user_type, user_id, is_dismissed)
            VALUES (%s, %s, %s, TRUE)
            ON CONFLICT (notice_id, user_type, user_id) DO UPDATE SET is_dismissed = TRUE
            """,
            (notice_id, user_type, ident),
        )
    return jsonify({"success": True})
