"""Session skip & make-up credit scheduling routes backed by normalized schema."""

from datetime import datetime
from zoneinfo import ZoneInfo
from flask import flash, redirect, render_template, request, session, url_for

from core.auth import login_required
from core.db import db_cursor
from core.security import clean_phone
from repositories import booking_repo
from services.booking_engine import generate_recurring_dates
from services.makeup_service import create_makeup_credit, get_available_makeup_credits
from services.package_tier_service import get_package_tier_info

_IST = ZoneInfo("Asia/Kolkata")


def _get_redirect_target(default_endpoint="calendar_page", **kwargs):
    referrer = request.referrer
    if referrer and ("login" not in referrer and "logout" not in referrer):
        return redirect(referrer)
    return redirect(url_for(default_endpoint, **kwargs))


def _verify_guest_booking_ownership(booking):
    if session.get("role") in ("trainer", "admin"):
        return True
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    if phone and clean_phone(booking.get("owner_phone")) == phone:
        return True
    user_name = (session.get("user_name") or "").strip().lower()
    return bool(user_name and user_name == (booking.get("owner_name") or "").strip().lower())


@login_required
def skip_session(booking_id, session_date):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found")
        return _get_redirect_target("calendar_page")

    if not _verify_guest_booking_ownership(booking):
        flash("Unauthorized action")
        return _get_redirect_target("calendar_page")

    pkg_tier = get_package_tier_info(booking.get("package"))
    total_skips_allowed = int(pkg_tier.get("total_skips") or 0)
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM makeup_credits WHERE booking_id = %s", (str(booking_id),))
        skips_used = cur.fetchone()[0] or 0

    if skips_used >= total_skips_allowed:
        flash("skip session exhausted. Sorry")
        return _get_redirect_target("calendar_page", booking=booking_id)

    if session_date not in (booking.get("calendar_dates") or []):
        flash("Invalid session date")
        return _get_redirect_target("calendar_page")

    try:
        time_part = (booking.get("time") or "").split("-")[0].strip()
        session_dt = datetime.strptime(f"{session_date} {time_part}", "%Y-%m-%d %I:%M %p").replace(tzinfo=_IST)
        now_ist = datetime.now(_IST)
        if session_dt <= now_ist:
            flash("You cannot skip a class that has already started or ended.")
            return _get_redirect_target("calendar_page", booking=booking_id)
        if (session_dt - now_ist).total_seconds() < 6 * 3600:
            flash("You can only skip a session at least 6 hours before it starts.")
            return _get_redirect_target("calendar_page", booking=booking_id)
    except Exception as exc:
        print("Skip session 6h rule warning:", exc)

    created = create_makeup_credit(
        booking_id,
        session_date,
        f"Skipped session for {booking.get('student', '')}",
    )
    if created:
        flash(f"Session on {session_date} marked as skipped. One make-up credit has been created.")
    else:
        flash("A make-up credit already exists for this session.")

    return _get_redirect_target("calendar_page", booking=booking_id, date=session_date)


@login_required
def undo_skip_session(booking_id, session_date):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found.")
        return _get_redirect_target("calendar_page")
    if not _verify_guest_booking_ownership(booking):
        flash("Unauthorized action")
        return _get_redirect_target("calendar_page")

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT id FROM makeup_credits
            WHERE booking_id = %s AND original_date = %s AND status = 'available'
            """,
            (str(booking_id), session_date),
        )
        credit_row = cur.fetchone()
        if not credit_row:
            flash("This skipped session cannot be undone.")
            return _get_redirect_target("calendar_page")

        credit_id = credit_row[0]
        cur.execute("SELECT id FROM makeup_requests WHERE credit_id = %s", (credit_id,))
        if cur.fetchone():
            flash("Cannot undo because a make-up request already exists.")
            return _get_redirect_target("calendar_page")

        cur.execute("DELETE FROM makeup_credits WHERE id = %s", (credit_id,))

    flash("Skipped session has been restored.")
    return _get_redirect_target("calendar_page", booking=booking_id, date=session_date)


@login_required
def makeup_request_form(booking_id):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found")
        return redirect(url_for("index"))
    if not _verify_guest_booking_ownership(booking):
        flash("Unauthorized action")
        return redirect(url_for("index"))

    credits = get_available_makeup_credits(booking_id)
    pending_credit_ids = {
        r.get("credit_id")
        for r in (booking.get("makeup_requests") or [])
        if str(r.get("status", "")).lower() in ("pending", "approved")
    }
    redeemable_credits = [c for c in credits if c["id"] not in pending_credit_ids]
    pending_requests = [
        r for r in (booking.get("makeup_requests") or [])
        if str(r.get("status", "")).lower() == "pending"
    ]
    if not redeemable_credits and not pending_requests:
        flash("No available make-up credits.")
        return redirect(url_for("index"))

    selected_credit_id = (request.args.get("credit_id") or "").strip()
    today_ist = datetime.now(_IST).date()
    for c in redeemable_credits:
        try:
            orig_dt = datetime.strptime(str(c["original_date"])[:10], "%Y-%m-%d").date()
            from datetime import timedelta
            min_dt = max(today_ist, orig_dt + timedelta(days=1))
            c["min_date"] = min_dt.strftime("%Y-%m-%d")
        except Exception:
            c["min_date"] = today_ist.strftime("%Y-%m-%d")

    return render_template(
        "makeup_request.html",
        booking_id=booking_id,
        student_name=booking.get("student") or "",
        credits=redeemable_credits,
        pending_requests=pending_requests,
        selected_credit_id=selected_credit_id,
        valid_until=booking.get("end_date") or "",
    )


@login_required
def submit_makeup_request():
    booking_id = (request.form.get("booking_id") or "").strip()
    credit_id = (request.form.get("credit_id") or "").strip()
    requested_date = (request.form.get("requested_date") or "").strip()
    if not booking_id or not credit_id or not requested_date:
        flash("All fields are required.")
        return _get_redirect_target("calendar_page")

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found.")
        return _get_redirect_target("calendar_page")
    if not _verify_guest_booking_ownership(booking):
        flash("Unauthorized action")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT original_date FROM makeup_credits
            WHERE id = %s AND booking_id = %s AND status = 'available'
            LIMIT 1
            """,
            (int(credit_id), str(booking_id)),
        )
        credit_row = cur.fetchone()
        if not credit_row:
            flash("Selected make-up credit is no longer available.")
            return _get_redirect_target("calendar_page")

        original_date = credit_row[0]
        today_ist = datetime.now(_IST).date()
        try:
            requested_dt = datetime.strptime(requested_date, "%Y-%m-%d").date()
            if requested_dt <= original_date:
                flash("Replacement date must be after the skipped session date.")
                return _get_redirect_target("calendar_page")
            if requested_dt < today_ist:
                flash("Replacement date cannot be in the past.")
                return _get_redirect_target("calendar_page")
            end_str = (booking.get("end_date") or "").strip()
            if end_str:
                end_dt = datetime.strptime(end_str[:10], "%Y-%m-%d").date()
                if requested_dt > end_dt:
                    flash("Replacement date must be within your package validity period.")
                    return _get_redirect_target("calendar_page")
        except ValueError:
            flash("Invalid replacement date.")
            return _get_redirect_target("calendar_page")

        # Ensure swimmer has no overlapping class or pending makeup on requested_date
        cur.execute(
            """
            SELECT id, start_date, end_date, selected_days, calendar_dates_override
            FROM bookings
            WHERE student_id = %s AND COALESCE(lifecycle_status, 'booked') <> 'cancelled'
            """,
            (booking["student_id"],),
        )
        for bid, s_dt, e_dt, s_days, cal_ovr in cur.fetchall():
            if cal_ovr:
                dates = [d.strip() for d in cal_ovr.split(",") if d.strip()]
            else:
                dates = generate_recurring_dates(str(s_dt), str(e_dt), s_days or "")
            if requested_date in dates and (str(bid) != str(booking_id) or requested_date != str(original_date)):
                flash("already you have session on this day")
                return _get_redirect_target("calendar_page", booking=booking_id, date=str(original_date))

        cur.execute(
            """
            SELECT mr.id FROM makeup_requests mr
            JOIN bookings b ON mr.booking_id = b.id
            WHERE b.student_id = %s AND mr.requested_date = %s AND mr.status IN ('pending', 'approved')
            """,
            (booking["student_id"], requested_date),
        )
        if cur.fetchone():
            flash("already you have session on this day")
            return _get_redirect_target("calendar_page", booking=booking_id, date=str(original_date))

        cur.execute(
            """
            SELECT 1 FROM makeup_requests
            WHERE credit_id = %s AND status IN ('pending', 'approved')
            LIMIT 1
            """,
            (int(credit_id),),
        )
        if cur.fetchone():
            flash("A make-up request already exists for this skipped session.")
            return _get_redirect_target("calendar_page")

        cur.execute(
            """
            INSERT INTO makeup_requests (credit_id, booking_id, original_date, requested_date, status, requested_by)
            VALUES (%s, %s, %s, %s, 'pending', %s)
            """,
            (int(credit_id), str(booking_id), original_date, requested_date, session.get("user_name")),
        )

    flash("Make-up request submitted successfully for admin approval.")
    return _get_redirect_target("calendar_page", booking=booking_id, date=str(original_date))


@login_required
def approve_makeup_request(request_id):
    role = session.get("role")
    if role not in ("trainer", "admin"):
        flash("Unauthorized action")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT mr.credit_id, b.trainer_username
            FROM makeup_requests mr
            JOIN bookings b ON b.id = mr.booking_id
            WHERE mr.id = %s AND mr.status = 'pending' LIMIT 1
            """,
            (request_id,),
        )
        row = cur.fetchone()
        if not row:
            flash("Pending make-up request not found.")
            return _get_redirect_target("calendar_page")

        if role == "trainer":
            trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
            if (row[1] or "").strip().lower() != trainer_user:
                flash("Unauthorized action")
                return redirect(url_for("index"))

        cur.execute(
            """
            UPDATE makeup_requests
            SET status = 'approved', approved_by = %s, decided_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (session.get("user_name"), request_id),
        )
        cur.execute(
            """
            UPDATE makeup_credits
            SET status = 'used', used_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (row[0],),
        )

    flash("Make-up request approved successfully.")
    return _get_redirect_target("calendar_page")


@login_required
def reject_makeup_request(request_id):
    role = session.get("role")
    if role not in ("trainer", "guest", "admin"):
        flash("Unauthorized action")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT mr.credit_id, mr.booking_id, b.trainer_username
            FROM makeup_requests mr
            JOIN bookings b ON b.id = mr.booking_id
            WHERE mr.id = %s AND mr.status = 'pending' LIMIT 1
            """,
            (request_id,),
        )
        row = cur.fetchone()
        if not row:
            flash("Pending make-up request not found.")
            return _get_redirect_target("calendar_page")

        if role == "guest":
            booking = booking_repo.get_booking_by_id(row[1])
            if not booking or not _verify_guest_booking_ownership(booking):
                flash("Unauthorized action")
                return redirect(url_for("index"))
        elif role == "trainer":
            trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
            if (row[2] or "").strip().lower() != trainer_user:
                flash("Unauthorized action")
                return redirect(url_for("index"))

        cur.execute("UPDATE makeup_credits SET status = 'available', used_at = NULL WHERE id = %s", (row[0],))
        cur.execute("DELETE FROM makeup_requests WHERE id = %s", (request_id,))

    flash("Pending make-up request has been revoked.")
    return _get_redirect_target("calendar_page")


def register_makeup_routes(app):
    """Register skip & make-up credit routes."""
    app.add_url_rule("/skip_session/<booking_id>/<session_date>", endpoint="skip_session", view_func=skip_session, methods=["POST"])
    app.add_url_rule("/undo_skip_session/<booking_id>/<session_date>", endpoint="undo_skip_session", view_func=undo_skip_session, methods=["POST"])
    app.add_url_rule("/makeup_request/<booking_id>", endpoint="makeup_request_form", view_func=makeup_request_form)
    app.add_url_rule("/submit_makeup_request", endpoint="submit_makeup_request", view_func=submit_makeup_request, methods=["POST"])
    app.add_url_rule("/approve_makeup_request/<int:request_id>", endpoint="approve_makeup_request", view_func=approve_makeup_request, methods=["POST"])
    app.add_url_rule("/reject_makeup_request/<int:request_id>", endpoint="reject_makeup_request", view_func=reject_makeup_request, methods=["POST"])
