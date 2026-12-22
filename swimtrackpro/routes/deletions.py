"""Booking deletion, approval, force-delete, force-complete, and force-pause routes."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import flash, jsonify, redirect, request, session, url_for

from core.auth import login_required
from core.db import db_cursor
from core.responses import get_payload
from core.security import clean_phone
from repositories import booking_repo
from services.booking_engine import parse_selected_days
from services.email_service import send_booking_deleted_alert, send_booking_deleted_email
from swimtrackpro.routes.bookings import _reschedule_remaining_dates, shift_end_date

_IST = ZoneInfo("Asia/Kolkata")
_WEEKDAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _wants_json():
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.is_json
        or request.form.get("is_ajax") == "true"
    )


def _fail(msg, redirect_endpoint="my_bookings_page", status=400):
    flash(msg, "warning" if status == 400 else "danger")
    if _wants_json():
        return jsonify({"success": False, "error": msg}), status
    return redirect(url_for(redirect_endpoint))


def _is_coach_authorized_for_booking(booking):
    role = session.get("role", "guest")
    if role == "admin":
        return True
    if role != "trainer":
        return False
    trainer_user = (session.get("trainer_username") or "").strip().lower()
    trainer_name = (session.get("user_name") or "").strip().lower()
    booking_trainer = (booking.get("trainer_username") or "").strip().lower()
    if booking_trainer in ("", "asdf", "unassigned"):
        return True
    if trainer_user and (booking_trainer == trainer_user or trainer_user in booking_trainer or booking_trainer in trainer_user):
        return True
    if trainer_name and (booking_trainer == trainer_name or trainer_name in booking_trainer or booking_trainer in trainer_name):
        return True
    return False


def _send_delete_emails(booking):
    if not booking:
        return
    info = {
        "id": booking.get("id"),
        "booking_code": booking.get("booking_code") or str(booking.get("id")),
        "student": booking.get("student") or "",
        "owner_name": booking.get("owner_name") or "",
        "owner_phone": booking.get("owner_phone") or "",
        "start_date": booking.get("start_date") or "",
        "time": booking.get("time") or "",
        "package": booking.get("package") or "",
        "email": booking.get("email") or "",
    }
    try:
        send_booking_deleted_email(info)
        send_booking_deleted_alert(info)
    except Exception as exc:
        print("Delete email notification warning:", exc)


@login_required
def delete_booking(booking_id):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return _fail("Booking not found", status=404)

    role = session.get("role", "guest")
    if role == "trainer":
        if not _is_coach_authorized_for_booking(booking):
            return _fail("Unauthorized action", status=403)
    elif role == "guest":
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        if phone and clean_phone(booking.get("owner_phone")) != phone:
            return _fail("Unauthorized action", status=403)

    if role not in ("admin", "trainer"):
        ist_today = datetime.now(_IST).strftime("%Y-%m-%d")
        ps = (booking.get("payment_status") or "").lower()
        ls = (booking.get("lifecycle_status") or "").lower()
        has_attended = bool((booking.get("attended_sessions") or "").strip())
        is_past_start = bool(booking.get("start_date") and str(booking["start_date"])[:10] < ist_today)
        if ls in ("active", "completed") or has_attended or (is_past_start and ps == "paid"):
            return _fail("Active bookings cannot be deleted.")

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (str(booking_id),))

    _send_delete_emails(booking)
    student_label = booking.get("student") or "Swimmer"
    msg = f"Booking for {student_label} deleted successfully."
    flash(msg, "success")
    if _wants_json():
        return jsonify({"success": True, "message": msg})
    return redirect(url_for("my_bookings_page"))


@login_required
def approve_delete(booking_id):
    if session.get("role") not in ("trainer", "admin"):
        flash("Unauthorized action", "danger")
        return redirect(url_for("index"))

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for("my_bookings_page"))
    if not _is_coach_authorized_for_booking(booking):
        flash("Unauthorized action", "danger")
        return redirect(url_for("my_bookings_page"))

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (str(booking_id),))

    _send_delete_emails(booking)
    flash(f"Delete approved for {booking.get('student') or 'Swimmer'}", "success")
    return redirect(request.referrer or url_for("my_bookings_page"))


@login_required
def reject_delete(booking_id):
    if session.get("role") not in ("trainer", "admin"):
        flash("Unauthorized action", "danger")
        return redirect(url_for("index"))

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for("my_bookings_page"))
    if not _is_coach_authorized_for_booking(booking):
        flash("Unauthorized action", "danger")
        return redirect(url_for("my_bookings_page"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET delete_requested = FALSE,
                delete_requested_at = NULL,
                delete_requested_by = NULL
            WHERE id = %s
            """,
            (str(booking_id),),
        )

    flash("Delete request rejected", "info")
    return redirect(request.referrer or url_for("my_bookings_page"))


def _parse_audit_inputs():
    payload = get_payload()
    try:
        classes_done = int(payload.get("classes_done") or 0)
    except (ValueError, TypeError):
        classes_done = 0
    try:
        amount_collected = float(payload.get("amount_collected") or 0.0)
    except (ValueError, TypeError):
        amount_collected = 0.0
    notes = (payload.get("notes") or "").strip()
    return payload, classes_done, amount_collected, notes


@login_required
def force_delete_booking(booking_id):
    role = session.get("role")
    if role not in ("trainer", "admin"):
        return _fail("Unauthorized action", status=403)

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return _fail("Booking not found", status=404)
    if not _is_coach_authorized_for_booking(booking):
        return _fail("You are not assigned to this booking", status=403)

    _, classes_done, amount_collected, notes = _parse_audit_inputs()
    performed_by = session.get("user_name") or session.get("trainer_username") or role
    student_name = booking.get("student") or "Swimmer"

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO booking_actions_audit (
                booking_id, account_id, action, performed_by, role, classes_done, amount_collected, notes
            ) VALUES (%s, %s, 'FORCE_DELETE', %s, %s, %s, %s, %s)
            """,
            (str(booking_id), booking.get("account_id"), performed_by, role, classes_done, amount_collected, notes),
        )
        cur.execute("DELETE FROM bookings WHERE id = %s", (str(booking_id),))

    _send_delete_emails(booking)
    flash(f"Booking for {student_name} was force-deleted (Classes done: {classes_done}, Collected: ₹{amount_collected:,.2f}).", "info")
    if _wants_json():
        return jsonify({
            "success": True,
            "message": f"Booking for {student_name} force-deleted cleanly.",
            "booking_id": str(booking_id),
        })
    return redirect(request.referrer or url_for("my_bookings_page"))


@login_required
def force_complete_booking(booking_id):
    role = session.get("role")
    if role not in ("trainer", "admin"):
        return _fail("Unauthorized action", status=403)

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return _fail("Booking not found", status=404)
    if not _is_coach_authorized_for_booking(booking):
        return _fail("You are not assigned to this booking", status=403)

    _, classes_done, amount_collected, notes = _parse_audit_inputs()
    performed_by = session.get("user_name") or session.get("trainer_username") or role
    student_name = booking.get("student") or "Swimmer"
    payment_status_val = "paid" if amount_collected > 0 else "not_paid"
    today_str = datetime.now(_IST).strftime("%Y-%m-%d")

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO booking_actions_audit (
                booking_id, account_id, action, performed_by, role, classes_done, amount_collected, notes
            ) VALUES (%s, %s, 'FORCE_COMPLETE', %s, %s, %s, %s, %s)
            """,
            (str(booking_id), booking.get("account_id"), performed_by, role, classes_done, amount_collected, notes),
        )
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'completed',
                is_force_completed = TRUE,
                force_completed_classes = %s,
                payment_status = %s,
                fee = %s,
                end_date = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (classes_done, payment_status_val, int(amount_collected), today_str, str(booking_id)),
        )

    flash(f"Booking for {student_name} marked as Force Completed! (Classes done: {classes_done}, Collected: ₹{amount_collected:,.2f}).", "success")
    if _wants_json():
        return jsonify({
            "success": True,
            "message": f"Booking for {student_name} marked as Completed.",
            "booking_id": str(booking_id),
        })
    return redirect(request.referrer or url_for("my_bookings_page"))


@login_required
def force_pause_booking(booking_id):
    role = session.get("role")
    if role not in ("trainer", "admin"):
        return _fail("Unauthorized action", status=403)

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return _fail("Booking not found", status=404)
    if not _is_coach_authorized_for_booking(booking):
        return _fail("You are not assigned to this booking", status=403)

    payload, classes_done, amount_collected, notes = _parse_audit_inputs()
    try:
        pause_days = max(1, min(int(payload.get("pause_days") or 30), 365))
    except (ValueError, TypeError):
        pause_days = 30

    today_dt = datetime.now(_IST).date()
    today_str = today_dt.strftime("%Y-%m-%d")
    auto_resume_dt = today_dt + timedelta(days=pause_days)
    auto_resume_date = auto_resume_dt.strftime("%Y-%m-%d")

    calendar_dates = booking.get("calendar_dates", [])
    skipped_dates = set(booking.get("skipped_dates") or [])
    attended_set = {d.strip() for d in str(booking.get("attended_sessions") or "").split(",") if d.strip()}
    unredeemed_skips = max(len(skipped_dates) - len(booking.get("used_makeup_dates") or []), 0)
    total_expected = len(calendar_dates) if calendar_dates else (classes_done + 8)
    remaining_count = max(total_expected - classes_done - unredeemed_skips, 0)
    if remaining_count <= 0:
        return _fail("All sessions in this package are already completed.", status=400)

    attended_past = [d for d in calendar_dates if d in attended_set and d <= today_str and d not in skipped_dates]
    other_past = [d for d in calendar_dates if d < today_str and d not in attended_set and d not in skipped_dates]
    candidates = attended_past + other_past
    if len(candidates) < classes_done and today_str in calendar_dates and today_str not in skipped_dates and today_str not in candidates:
        candidates.append(today_str)
    completed_dates = sorted(candidates[:classes_done])

    new_calendar, cal_end = _reschedule_remaining_dates(
        completed_dates, auto_resume_dt, remaining_count, booking.get("selected_days", "")
    )
    base_orig_end = booking.get("original_end_date") or booking.get("end_date") or today_str
    prior_used = int(booking.get("used_pause_days") or 0)
    shifted_end = shift_end_date(base_orig_end, prior_used + pause_days, auto_resume_date)
    new_end_date = max(shifted_end, cal_end)

    performed_by = session.get("user_name") or session.get("trainer_username") or role
    student_name = booking.get("student") or "Swimmer"
    pause_reason = f"Force Paused by {role.title()}" + (f": {notes}" if notes else "")
    new_fee = int(amount_collected) if amount_collected > 0 else int(booking.get("fee") or 0)
    existing_ps = (booking.get("payment_status") or "not_paid").strip().lower()
    new_ps = existing_ps
    synced_attended = ",".join(completed_dates)

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO booking_actions_audit (
                booking_id, account_id, action, performed_by, role, classes_done, amount_collected, notes
            ) VALUES (%s, %s, 'FORCE_PAUSE', %s, %s, %s, %s, %s)
            """,
            (str(booking_id), booking.get("account_id"), performed_by, role, classes_done, amount_collected, f"Pause {pause_days} days. {notes}"),
        )
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'paused',
                pause_count = COALESCE(pause_count, 0) + 1,
                pause_start_date = %s,
                pause_end_date = %s,
                auto_resume_date = %s,
                paused_days = %s,
                pause_reason = %s,
                pause_other_reason = %s,
                attended_sessions = %s,
                calendar_dates_override = %s,
                end_date = %s,
                original_end_date = COALESCE(original_end_date, %s),
                remaining_classes_at_pause = %s,
                fee = %s,
                payment_status = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                today_str, auto_resume_date, auto_resume_date, pause_days,
                pause_reason, notes, synced_attended, ",".join(new_calendar), new_end_date,
                booking.get("end_date"), remaining_count, new_fee, new_ps, str(booking_id),
            ),
        )
        cur.execute(
            """
            INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, resume_date, reason, ip_address)
            VALUES (%s, 'FORCE_PAUSE', %s, %s, %s, %s, %s)
            """,
            (
                str(booking_id), performed_by, today_str, auto_resume_date,
                f"Force Paused ({pause_days} days). Classes done: {classes_done}. Reason: {notes or 'Force Paused'}",
                request.remote_addr or "",
            ),
        )

    flash(f"Booking for {student_name} was Force Paused for {pause_days} days (Classes done: {classes_done}, Collected: ₹{amount_collected:,.2f}).", "warning")
    if _wants_json():
        return jsonify({
            "success": True,
            "message": f"Booking for {student_name} Force Paused successfully for {pause_days} days.",
            "booking_id": str(booking_id),
        })
    return redirect(request.referrer or url_for("my_bookings_page"))


def register_deletions_routes(app):
    """Register booking deletion, approval, and coach/admin force-action routes."""
    app.add_url_rule("/delete/<booking_id>", endpoint="delete_booking", view_func=delete_booking, methods=["GET", "POST"])
    app.add_url_rule("/approve_delete/<booking_id>", endpoint="approve_delete", view_func=approve_delete, methods=["POST"])
    app.add_url_rule("/reject_delete/<booking_id>", endpoint="reject_delete", view_func=reject_delete, methods=["POST"])
    app.add_url_rule("/booking/force_delete/<booking_id>", endpoint="force_delete_booking", view_func=force_delete_booking, methods=["POST"])
    app.add_url_rule("/booking/force_complete/<booking_id>", endpoint="force_complete_booking", view_func=force_complete_booking, methods=["POST"])
    app.add_url_rule("/booking/force_pause/<booking_id>", endpoint="force_pause_booking", view_func=force_pause_booking, methods=["POST"])
