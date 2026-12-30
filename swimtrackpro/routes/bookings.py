"""Booking lifecycle routes: create, edit/update, renew, pause/resume, checkout & demo checks."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import flash, jsonify, redirect, render_template, request, session, url_for

from core.auth import login_required
from core.db import db_cursor
from core.responses import get_payload
from core.security import clean_phone
from repositories import account_repo, booking_repo, trainer_repo, visitor_repo
from services.booking_engine import (
    generate_booking_code,
    generate_booking_id,
    generate_recurring_dates,
    parse_selected_days,
)
from services.email_service import send_booking_alert_email, send_booking_confirmation_email
from services.package_tier_service import get_package_tier_info
from services.pricing_service import calculate_discounted_fee, get_pricing_config_dict, normalize_package_key
from services.settings_service import get_setting
from services.terms_service import get_terms_metadata, record_user_consent
from services.validation_service import validate_contact_number

_IST = ZoneInfo("Asia/Kolkata")
_WEEKDAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def is_date_holiday_or_closed(date_str):
    holidays = get_setting("public_holidays", ["2026-08-15", "2026-10-02", "2026-12-25"])
    closures = get_setting("pool_closures", [])
    return (date_str in holidays) or (date_str in closures)


def _wants_ajax():
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.is_json
        or request.form.get("is_ajax") == "true"
    )


def _fail_response(msg, redirect_to="/booking", status=400, **extra):
    if _wants_ajax():
        payload = {"success": False, "error": msg}
        payload.update(extra)
        return jsonify(payload), status
    flash(msg, "warning" if status == 400 else "danger")
    return redirect(redirect_to)


def _compute_package_dates_and_fee(package_raw, start_date_str, end_date_str, selected_days_raw, persons, custom_fee=0, trainer_override_fee=None):
    """Normalize package key, compute end_date, selected_days, session_count, and total fee."""
    try:
        start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except ValueError:
        return None, "Invalid start date format."

    pkg_lower = (package_raw or "Single").strip().lower()
    if "demo" in pkg_lower:
        package = "Demo"
        end_date = start_date_str
        selected_days = start_dt.strftime("%A")
        fee = 0
        return {
            "package": package,
            "start_date": start_date_str,
            "end_date": end_date,
            "selected_days": selected_days,
            "fee": fee,
        }, None

    if "single" in pkg_lower:
        package = "Single"
        end_date = start_date_str
        selected_days = start_dt.strftime("%A")
        fee = calculate_discounted_fee("Single", persons)
    elif "custom" in pkg_lower:
        package = "Custom"
        end_date = end_date_str or start_date_str
        selected_days = (selected_days_raw or "").strip()
        dates = generate_recurring_dates(start_date_str, end_date, selected_days)
        session_count = max(1, len(dates))
        fee = custom_fee if custom_fee > 0 else calculate_discounted_fee("Custom", persons, session_count=session_count)
    else:
        tier = get_package_tier_info(package_raw)
        package = tier.get("key") or "Monthly"
        months = int(tier.get("months") or 1)
        end_dt = start_dt + timedelta(days=(30 * months))
        end_date = end_date_str or end_dt.strftime("%Y-%m-%d")
        selected_days = (selected_days_raw or "").strip()
        days_per_week = len([d for d in selected_days.split(",") if d.strip()])
        if package == "Monthly" and days_per_week <= 0:
            return None, "Please select weekly training days for a Monthly package."
        session_count = days_per_week if package == "Monthly" else None
        quote_pkg = normalize_package_key(package, weekly_days=days_per_week or None)
        fee = calculate_discounted_fee(quote_pkg, persons, session_count=session_count)

    if trainer_override_fee is not None and str(trainer_override_fee).strip() != "":
        try:
            fee = int(float(trainer_override_fee))
        except ValueError:
            pass

    return {
        "package": package,
        "start_date": start_date_str,
        "end_date": end_date,
        "selected_days": selected_days,
        "fee": int(fee),
    }, None


def shift_end_date(date_str, delta_days, fallback_str):
    """Shift a YYYY-MM-DD date string by delta_days calendar days cleanly."""
    try:
        dt = datetime.strptime(str(date_str or "")[:10], "%Y-%m-%d").date()
        return (dt + timedelta(days=int(delta_days or 0))).strftime("%Y-%m-%d")
    except ValueError:
        return fallback_str


def _reschedule_remaining_dates(completed_dates, resume_dt, remaining_count, selected_days):
    valid_days = {_WEEKDAY_MAP[d] for d in parse_selected_days(selected_days) if d in _WEEKDAY_MAP}
    rescheduled = []
    temp_date = resume_dt
    while len(rescheduled) < remaining_count:
        if not valid_days or temp_date.weekday() in valid_days:
            candidate = temp_date.strftime("%Y-%m-%d")
            if not is_date_holiday_or_closed(candidate):
                rescheduled.append(candidate)
        temp_date += timedelta(days=1)
        if (temp_date - resume_dt).days > 730:
            break
    combined = list(completed_dates) + rescheduled
    end_str = combined[-1] if combined else resume_dt.strftime("%Y-%m-%d")
    return combined, end_str


def book():
    """Create a new booking (both authenticated users and public quick-book guests)."""
    if session.get("role") == "trainer":
        return _fail_response("Coaches cannot book sessions directly.", redirect_to=url_for("index"), status=403)

    student = (request.form.get("student") or request.form.get("name") or request.form.get("owner_name") or "").strip()
    if not student:
        return _fail_response("Please enter the swimmer / full name.")

    ist_now = datetime.now(_IST).replace(tzinfo=None)
    ist_today_str = ist_now.strftime("%Y-%m-%d")
    date_str = (request.form.get("date") or request.form.get("start_date") or ist_today_str).strip()
    time_str = (request.form.get("time") or "").strip()
    location_str = (request.form.get("location") or "").strip()
    email = (request.form.get("email") or "").strip()
    package_raw = request.form.get("package", "Single")
    end_date_raw = (request.form.get("end_date") or "").strip()
    persons = int(request.form.get("persons") or 1)
    selected_days_raw = request.form.get("selected_days", "")
    raw_trainer = (request.form.get("trainer_username") or "asdf").strip()
    coach_obj = trainer_repo.get_trainer_by_username(raw_trainer)
    if not coach_obj:
        return _fail_response("Selected coach was not found. Please pick an active coach.")
    if not coach_obj.get("is_approved") or coach_obj.get("is_blocked") or not coach_obj.get("is_active", True):
        return _fail_response("Selected coach is currently inactive or unavailable for new bookings. Please choose an active coach.")
    trainer_username = coach_obj["username"]
    skill_level = (request.form.get("skill_level") or "Beginner").strip()
    lat = request.form.get("latitude")
    lng = request.form.get("longitude")

    if not time_str:
        return _fail_response("Please select a preferred session time slot.")
    if not location_str:
        return _fail_response("Please provide your apartment, villa, or pool location for doorstep coaching.")

    # Reject past date or passed today IST slot
    try:
        selected_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        if selected_date < ist_now.date():
            return _fail_response("Cannot book sessions for past dates.")
        start_time_part = time_str.split("-")[0].strip()
        slot_time = datetime.strptime(start_time_part, "%I:%M %p").time()
        if selected_date == ist_now.date() and datetime.combine(selected_date, slot_time) <= ist_now:
            return _fail_response(f"The selected slot ({time_str}) for today has already passed.")
    except ValueError:
        return _fail_response("Invalid date or time slot format.")

    raw_phone = (request.form.get("phone") or request.form.get("owner_phone") or session.get("guest_phone") or session.get("phone") or "").strip()
    owner_phone = clean_phone(raw_phone)
    is_valid_phone, phone_err = validate_contact_number(owner_phone)
    if not is_valid_phone:
        return _fail_response(phone_err or "Invalid 10-digit mobile number.")

    owner_name = (session.get("user_name") or request.form.get("owner_name") or student).strip()
    require_consent = str(request.form.get("require_consent") or "").strip().lower() in ("true", "1", "yes", "on")
    consent_accepted = str(request.form.get("consent_accepted") or "").strip().lower() in ("true", "1", "yes", "on")
    if require_consent and not consent_accepted:
        return _fail_response("Please read and accept the Terms & Conditions to proceed.")

    # Prevent unauthenticated public bookers from colliding with an existing registered phone
    if not session.get("user_name"):
        existing_info = account_repo.get_guest_recovery_info(owner_phone)
        if existing_info["is_blocked"]:
            return _fail_response("Your account has been suspended by the administrator.", status=403)
        if existing_info["found"]:
            return _fail_response(
                "User already exists with this mobile number. Please log in first (or use Find my Login Details) to book under your account.",
                redirect_to=url_for("index", login="true", role="guest", prefill_phone=owner_phone),
                existing_user=True,
            )

    try:
        custom_fee = int(float(request.form.get("fee") or 0))
    except ValueError:
        custom_fee = 0
    trainer_override = request.form.get("fee") if session.get("role") in ("admin", "trainer") else None

    computed, err = _compute_package_dates_and_fee(
        package_raw,
        date_str,
        end_date_raw,
        selected_days_raw,
        persons,
        custom_fee=custom_fee,
        trainer_override_fee=trainer_override,
    )
    if err:
        return _fail_response(err)

    package = computed["package"]
    start_date = computed["start_date"]
    end_date = computed["end_date"]
    selected_days = computed["selected_days"]
    fee = computed["fee"]

    if package == "Demo":
        if booking_repo.has_used_demo(phone=owner_phone, student_name=student):
            return _fail_response("Demo class has already been availed once for this account/swimmer. Please choose Single or a Monthly package.")

    # Resolve or create normalized Account + Student + Client Location
    existing_acc = account_repo.find_account_by_phone(owner_phone)
    acc = existing_acc or account_repo.get_or_create_guest_account(owner_phone, owner_name, email=email, mark_login=False)
    if consent_accepted and acc:
        terms_ver = get_terms_metadata()["version"]
        consent_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")
        record_user_consent("guest", version=terms_ver, ip_addr=consent_ip, account_id=acc["id"])
        if session.get("role") == "guest":
            session["consent_version"] = terms_ver

    conflicts = booking_repo.check_slot_conflicts(
        trainer_username=trainer_username,
        start_date_str=start_date,
        end_date_str=end_date,
        selected_days=selected_days,
        time_str=time_str,
        location_str=location_str,
        account_id=acc["id"],
        student_name=student,
    )
    if conflicts["duplicate_error"]:
        return _fail_response(conflicts["duplicate_error"])
    if conflicts["location_conflict"]:
        return _fail_response(conflicts["location_conflict"])

    lat_val = float(lat) if lat not in (None, "") else None
    lng_val = float(lng) if lng not in (None, "") else None
    student_rec = account_repo.ensure_student(acc["id"], student, skill_level=skill_level)
    loc_rec = account_repo.ensure_client_location(acc["id"], location_str, latitude=lat_val, longitude=lng_val)
    location_id = loc_rec["id"] if loc_rec else None

    booking_id = generate_booking_id(student, start_date, time_str)
    is_demo = package == "Demo"
    payment_status = "paid" if is_demo else "unconfirmed"
    lifecycle_status = "active" if is_demo else "booked"
    allocated_pause = int(get_package_tier_info(package).get("pause_days") or 0)

    with db_cursor(commit=True) as cur:
        booking_code = generate_booking_code(cur)
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, location_id,
                trainer_username, created_by, start_date, end_date, package,
                selected_days, location_snapshot, session_time, persons, fee,
                payment_status, lifecycle_status, allocated_pause_days
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s
            )
            """,
            (
                booking_id, booking_code, acc["id"], student_rec["id"], location_id,
                trainer_username, session.get("user_name") or owner_name, start_date, end_date, package,
                selected_days, location_str, time_str, persons, int(fee),
                payment_status, lifecycle_status, allocated_pause,
            ),
        )

    if is_demo:
        if not session.get("user_name"):
            acc = account_repo.get_or_create_guest_account(owner_phone, owner_name, email=email, mark_login=True)
            session.permanent = True
            session["user_name"] = acc["owner_name"]
            session["role"] = "guest"
            session["guest_phone"] = owner_phone
            session["phone"] = owner_phone
            session["account_id"] = acc["id"]
            session["id_number"] = acc.get("id_number") or ""

        mail_payload = {
            "id": booking_id,
            "booking_code": booking_code,
            "student": student,
            "date": start_date,
            "time": time_str,
            "fee": 0,
            "persons": persons,
            "package": package,
            "location": location_str,
            "email": email or acc.get("email") or "",
            "owner_name": owner_name,
            "owner_phone": owner_phone,
            "trainer_username": trainer_username,
        }
        try:
            send_booking_confirmation_email(mail_payload)
            send_booking_alert_email(mail_payload)
        except Exception as exc:
            print("Demo confirmation email warning:", exc)

        flash("Your Demo booking has been confirmed! Welcome to SwimTrackPro.", "success")
        redirect_url = "/my-bookings?booking_success=true"
    else:
        session["pending_booking_id"] = booking_id
        session["pending_guest_name"] = owner_name
        session["pending_guest_phone"] = owner_phone
        redirect_url = f"/payment_options/{booking_id}"

    visitor_repo.record_request_event(
        "booking_submitted",
        path="/book",
        account_id=acc["id"],
        user_label=owner_name,
        role_override=session.get("role") or "guest",
    )

    if _wants_ajax():
        return jsonify({
            "success": True,
            "booking_id": booking_id,
            "redirect_url": redirect_url,
            "co_swimmers": conflicts["group_swimmers"],
        })
    return redirect(redirect_url)


@login_required
def _edit_form_package_value(raw_package):
    """Map stored booking package names to exact editBooking.html <select> option values."""
    clean = str(raw_package or "").strip().lower()
    if clean == "demo":
        return "Demo"
    if clean == "single":
        return "Single"
    if clean == "custom":
        return "Custom"
    if clean in ("3_months", "3months", "3-months", "3 months", "long term (3 months)"):
        return "3_months"
    if clean in ("6_months", "6months", "6-months", "6 months", "long term (6 months)"):
        return "6_months"
    if clean in ("9_months", "9months", "9-months", "9 months", "long term (9 months)"):
        return "9_months"
    if clean in ("12_months", "12months", "12-months", "12 months", "1 year", "1_year", "long term (1 year)"):
        return "12_months"
    if clean == "monthly" or clean.startswith("monthly"):
        return "Monthly"
    canon = normalize_package_key(raw_package)
    if canon == "demo":
        return "Demo"
    if canon == "single":
        return "Single"
    if canon == "custom":
        return "Custom"
    if canon in ("3_months", "6_months", "9_months", "12_months"):
        return canon
    return "Monthly"


@login_required
def edit_booking(booking_id):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for("my_bookings_page"))

    role = session.get("role", "guest")
    if role == "trainer":
        trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
        if (booking.get("trainer_username") or "").strip().lower() != trainer_user:
            flash("Unauthorized action", "danger")
            return redirect(url_for("my_bookings_page"))
    elif role == "guest":
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        if phone and clean_phone(booking.get("owner_phone")) != phone:
            flash("Unauthorized action", "danger")
            return redirect(url_for("my_bookings_page"))

    raw_days = booking.get("selected_days") or ""
    selected_days_list = [d.strip() for d in str(raw_days).split(",") if d.strip()]
    booking_prepared = dict(booking)
    booking_prepared["normalized_package"] = _edit_form_package_value(booking.get("package"))
    booking_prepared["selected_days_list"] = selected_days_list

    active_trainers = trainer_repo.list_approved_coaches()
    assigned_u = (booking.get("trainer_username") or "").strip().lower()
    if assigned_u and not any((t.get("username") or "").strip().lower() == assigned_u for t in active_trainers):
        assigned_coach = trainer_repo.get_trainer_by_username(assigned_u)
        if assigned_coach:
            active_trainers = [assigned_coach] + list(active_trainers)

    return render_template(
        "editBooking.html",
        booking=booking_prepared,
        role=role,
        trainers=active_trainers,
        pricing_config=get_pricing_config_dict(),
    )


@login_required
def update_booking(booking_id):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found", "warning")
        return redirect(url_for("my_bookings_page"))

    role = session.get("role", "guest")
    if role == "trainer":
        trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
        if (booking.get("trainer_username") or "").strip().lower() != trainer_user:
            flash("Unauthorized action", "danger")
            return redirect(url_for("my_bookings_page"))
    elif role == "guest":
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        if phone and clean_phone(booking.get("owner_phone")) != phone:
            flash("Unauthorized action", "danger")
            return redirect(url_for("my_bookings_page"))

    student = (request.form.get("student") or booking.get("student") or "").strip()
    start_date = (request.form.get("date") or request.form.get("start_date") or booking.get("start_date") or "").strip()
    package = (request.form.get("package") or booking.get("package") or "Single").strip()
    end_date = (request.form.get("end_date") or booking.get("end_date") or start_date).strip()
    if package in ("Single", "Demo"):
        end_date = start_date
    days_list = [d.strip() for d in request.form.getlist("selected_days") if d.strip()]
    selected_days = ",".join(days_list) if days_list else (booking.get("selected_days") or "").strip()
    location = (request.form.get("location") or booking.get("location") or "").strip()
    time_str = (request.form.get("time") or booking.get("time") or "").strip()
    persons = int(request.form.get("persons") or booking.get("persons") or 1)
    fee = int(float(request.form.get("fee") or booking.get("fee") or 0))

    existing_ps = (booking.get("payment_status") or "not_paid").strip().lower()
    payment_choice = (request.form.get("payment_status") or "").strip().lower()
    if role in ("admin", "trainer"):
        if payment_choice == "paid":
            new_payment_status = "paid"
        elif payment_choice in ("pending", "pending_verification", "pending verification"):
            new_payment_status = "pending_verification"
        elif payment_choice in ("not paid", "not_paid", "unpaid", "pay_later", "pay later"):
            new_payment_status = "not_paid"
        else:
            new_payment_status = existing_ps
    else:
        if existing_ps == "paid":
            new_payment_status = "paid"
        elif payment_choice == "paid":
            new_payment_status = "pending_verification"
        elif payment_choice in ("not paid", "not_paid", "unpaid"):
            new_payment_status = "not_paid"
        else:
            new_payment_status = existing_ps

    raw_trainer = booking.get("trainer_username") or "asdf"
    is_admin = role in ("admin", "trainer")
    is_active = new_payment_status == "paid" or booking.get("lifecycle_status") == "active"
    if (is_admin or not is_active) and request.form.get("trainer_username"):
        raw_trainer = request.form.get("trainer_username")
    trainer_username = trainer_repo.resolve_canonical_username(raw_trainer)
    if not trainer_username:
        flash("Selected coach was not found. Please pick an active coach.", "warning")
        return redirect(url_for("edit_booking", booking_id=booking_id))

    conflicts = booking_repo.check_slot_conflicts(
        trainer_username=trainer_username,
        start_date_str=start_date,
        end_date_str=end_date,
        selected_days=selected_days,
        time_str=time_str,
        location_str=location,
        account_id=booking.get("account_id"),
        student_name=student,
        exclude_booking_id=booking_id,
    )
    if conflicts["duplicate_error"] or conflicts["location_conflict"]:
        flash(conflicts["duplicate_error"] or conflicts["location_conflict"], "warning")
        return redirect(url_for("edit_booking", booking_id=booking_id))

    student_rec = account_repo.ensure_student(booking["account_id"], student)
    loc_rec = account_repo.ensure_client_location(booking["account_id"], location)
    location_id = loc_rec["id"] if loc_rec else None

    schedule_changed = (
        start_date != (booking.get("start_date") or "")
        or end_date != (booking.get("end_date") or "")
        or package.lower() != (booking.get("package") or "").lower()
        or selected_days.lower() != (booking.get("selected_days") or "").lower()
    )

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET student_id = %s,
                location_id = %s,
                start_date = %s,
                end_date = %s,
                package = %s,
                selected_days = %s,
                calendar_dates_override = CASE WHEN %s THEN '' ELSE calendar_dates_override END,
                location_snapshot = %s,
                session_time = %s,
                fee = %s,
                persons = %s,
                payment_status = %s,
                trainer_username = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                student_rec["id"], location_id, start_date, end_date, package,
                selected_days, schedule_changed, location, time_str, fee, persons, new_payment_status,
                trainer_username, str(booking_id),
            ),
        )

    flash("Booking updated successfully!", "success")
    return redirect(url_for("my_bookings_page"))


@login_required
def pause_booking():
    if session.get("role") == "trainer":
        return jsonify({"success": False, "error": "Coaches cannot pause bookings."}), 403

    payload = get_payload()
    booking_id = payload.get("booking_id")
    reason = (payload.get("reason") or "Personal").strip()
    other_reason = (payload.get("other_reason") or "").strip()
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404

    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    if session.get("role") == "guest" and phone and clean_phone(booking.get("owner_phone")) != phone:
        return jsonify({"success": False, "error": "Unauthorized action."}), 403

    if booking.get("is_completed") or booking.get("delete_requested") or booking.get("lifecycle_status") == "cancelled":
        return jsonify({"success": False, "error": "Completed, cancelled, or delete-requested bookings cannot be paused."}), 400

    pkg_tier = get_package_tier_info(booking.get("package"))
    if not pkg_tier.get("is_long_term"):
        return jsonify({
            "success": False,
            "error": "Pause package is only available for 3, 6, 9 and 12-month memberships. Monthly packages include up to 3 skip sessions.",
        }), 400

    available_pause_days = int(booking.get("available_pause_days", 0))
    if available_pause_days <= 0:
        return jsonify({"success": False, "error": "All allocated pause days for this membership have been exhausted."}), 400
    if booking.get("lifecycle_status") == "paused":
        return jsonify({"success": False, "error": "Booking is already paused."}), 400

    today_date = datetime.now(_IST).date()
    start_date_str = (payload.get("start_date") or "").strip() or today_date.strftime("%Y-%m-%d")
    try:
        start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except ValueError:
        start_dt = today_date
        start_date_str = today_date.strftime("%Y-%m-%d")

    if start_dt < today_date:
        return jsonify({"success": False, "error": "Pause start date cannot be in the past."}), 400

    pause_days_input = payload.get("pause_days")
    end_date_param = (payload.get("end_date") or "").strip()
    if pause_days_input:
        try:
            requested_days = int(pause_days_input)
        except ValueError:
            requested_days = 7
    elif end_date_param:
        try:
            requested_days = (datetime.strptime(end_date_param, "%Y-%m-%d").date() - start_dt).days
        except ValueError:
            requested_days = 7
    else:
        requested_days = 7

    if requested_days < 1:
        return jsonify({"success": False, "error": "Pause duration must be at least 1 day."}), 400
    if requested_days > available_pause_days:
        return jsonify({"success": False, "error": f"Requested pause of {requested_days} days exceeds your available balance of {available_pause_days} days."}), 400

    auto_resume_dt = start_dt + timedelta(days=requested_days)
    auto_resume_date = auto_resume_dt.strftime("%Y-%m-%d")
    calendar_dates = booking.get("calendar_dates", [])
    completed_dates = [d for d in calendar_dates if d < start_date_str]
    remaining_count = len([d for d in calendar_dates if d >= start_date_str])
    if remaining_count <= 0:
        return jsonify({"success": False, "error": "All classes are already completed."}), 400

    new_calendar, cal_end = _reschedule_remaining_dates(completed_dates, auto_resume_dt, remaining_count, booking.get("selected_days", ""))
    base_orig_end = booking.get("original_end_date") or booking.get("end_date") or auto_resume_date
    prior_used = int(booking.get("used_pause_days") or 0)
    shifted_end = shift_end_date(base_orig_end, prior_used + requested_days, auto_resume_date)
    new_end_date = max(shifted_end, cal_end)

    with db_cursor(commit=True) as cur:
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
                calendar_dates_override = %s,
                end_date = %s,
                original_end_date = COALESCE(original_end_date, %s),
                remaining_classes_at_pause = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                start_date_str, auto_resume_date, auto_resume_date, requested_days,
                reason, other_reason, ",".join(new_calendar), new_end_date,
                booking.get("end_date"), remaining_count, booking_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, resume_date, reason, ip_address)
            VALUES (%s, 'PAUSE', %s, %s, %s, %s, %s)
            """,
            (
                booking_id, session.get("user_name"), start_date_str, auto_resume_date,
                f"Paused for {requested_days} days. Reason: {reason}: {other_reason}" if other_reason else f"Paused for {requested_days} days. Reason: {reason}",
                request.remote_addr or "",
            ),
        )

    return jsonify({
        "success": True,
        "message": (
            f"Package paused for {requested_days} days. Auto-resumes on "
            f"{auto_resume_dt.strftime('%d %b %Y')}. Membership expiry extended to "
            f"{datetime.strptime(new_end_date, '%Y-%m-%d').strftime('%d %b %Y')}."
        ),
    })


@login_required
def resume_booking():
    payload = get_payload()
    booking_id = payload.get("booking_id")
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404

    role = session.get("role", "guest")
    if role == "trainer":
        trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
        if (booking.get("trainer_username") or "").strip().lower() != trainer_user:
            return jsonify({"success": False, "error": "You are not assigned to this booking."}), 403
    elif role == "guest":
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        if phone and clean_phone(booking.get("owner_phone")) != phone:
            return jsonify({"success": False, "error": "Unauthorized action."}), 403

    if booking.get("lifecycle_status") != "paused":
        return jsonify({"success": False, "error": "Package is not currently paused."}), 400

    current_date = datetime.now(_IST).date()
    today_str = current_date.strftime("%Y-%m-%d")
    start_date_str = booking.get("pause_start_date") or today_str
    try:
        start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except ValueError:
        start_dt = current_date

    scheduled_days = int(booking.get("paused_days") or 0)
    actual_days = max(0, (current_date - start_dt).days)
    if scheduled_days > 0:
        actual_days = min(actual_days, scheduled_days)
        refund_days = max(0, scheduled_days - actual_days)
    else:
        refund_days = 0

    calendar_dates = booking.get("calendar_dates", [])
    skipped_dates = set(booking.get("skipped_dates") or [])
    attended_set = {d.strip() for d in str(booking.get("attended_sessions") or "").split(",") if d.strip()}
    unredeemed_skips = max(len(skipped_dates) - len(booking.get("used_makeup_dates") or []), 0)
    completed_dates = [
        d for d in calendar_dates
        if d not in skipped_dates and (d < today_str or d in attended_set)
    ]
    remaining_count = int(
        booking.get("remaining_classes_at_pause")
        or max(len(calendar_dates) - len(completed_dates) - unredeemed_skips, 0)
    )
    if remaining_count <= 0:
        return jsonify({"success": False, "error": "No remaining sessions to reschedule."}), 400

    new_calendar, cal_end = _reschedule_remaining_dates(completed_dates, current_date, remaining_count, booking.get("selected_days", ""))
    base_orig_end = booking.get("original_end_date") or booking.get("end_date") or today_str
    prior_used = int(booking.get("used_pause_days") or 0)
    shifted_end = shift_end_date(base_orig_end, prior_used + actual_days, today_str)
    new_end_date = max(shifted_end, cal_end)

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'active',
                used_pause_days = COALESCE(used_pause_days, 0) + %s,
                auto_resume_date = NULL,
                pause_end_date = %s,
                calendar_dates_override = %s,
                end_date = %s,
                remaining_classes_at_pause = NULL,
                resume_type = 'EARLY',
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (actual_days, today_str, ",".join(new_calendar), new_end_date, booking_id),
        )
        cur.execute(
            """
            INSERT INTO package_pause_audit (booking_id, action, performed_by, resume_date, is_auto_resume, reason, ip_address)
            VALUES (%s, 'RESUME_EARLY', %s, %s, FALSE, %s, %s)
            """,
            (
                booking_id, session.get("user_name"), today_str,
                f"Early resume. {actual_days} pause days used, {refund_days} days refunded to pause pool.",
                request.remote_addr or "",
            ),
        )

    return jsonify({
        "success": True,
        "message": f"Package resumed successfully! {refund_days} unused pause days have been credited back to your pool.",
    })


@login_required
def approve_pause():
    if session.get("role") not in ("trainer", "admin"):
        return jsonify({"success": False, "error": "Unauthorized action."}), 403

    booking_id = get_payload().get("booking_id")
    if not booking_id:
        return jsonify({"success": False, "error": "Booking ID is required."}), 400

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404
    if booking.get("lifecycle_status") != "pause_pending":
        return jsonify({"success": False, "error": "No pending pause request found for this booking."}), 400

    today_date = datetime.now(_IST).date()
    today_str = today_date.strftime("%Y-%m-%d")
    auto_resume_date = (today_date + timedelta(days=7)).strftime("%Y-%m-%d")
    calendar_dates = booking.get("calendar_dates", [])
    completed_count = int(booking.get("completed_classes", 0))
    completed_dates = calendar_dates[:completed_count]
    remaining_classes = max(0, len(calendar_dates) - completed_count)

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'paused',
                pause_count = COALESCE(pause_count, 0) + 1,
                pause_start_date = %s,
                auto_resume_date = %s,
                calendar_dates_override = %s,
                end_date = %s,
                pause_approved_by = %s,
                pause_approved_on = CURRENT_TIMESTAMP,
                remaining_classes_at_pause = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                today_str, auto_resume_date, ",".join(completed_dates),
                completed_dates[-1] if completed_dates else today_str,
                session.get("user_name"), remaining_classes, booking_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, reason, ip_address)
            VALUES (%s, 'PAUSE_APPROVED', %s, %s, 'Pause request approved.', %s)
            """,
            (booking_id, session.get("user_name"), today_str, request.remote_addr or ""),
        )

    return jsonify({"success": True, "message": "Package pause request has been approved."})


@login_required
def reject_pause():
    if session.get("role") not in ("trainer", "admin"):
        return jsonify({"success": False, "error": "Unauthorized action."}), 403

    payload = get_payload()
    booking_id = payload.get("booking_id")
    rejection_reason = (payload.get("rejection_reason") or "").strip()
    if not booking_id or not rejection_reason:
        return jsonify({"success": False, "error": "Booking ID and rejection reason are required."}), 400

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return jsonify({"success": False, "error": "Booking not found."}), 404
    if booking.get("lifecycle_status") != "pause_pending":
        return jsonify({"success": False, "error": "No pending pause request found for this booking."}), 400

    today_str = datetime.now(_IST).strftime("%Y-%m-%d")
    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET lifecycle_status = 'active',
                pause_rejected_by = %s,
                pause_rejected_on = CURRENT_TIMESTAMP,
                rejection_reason = %s,
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (session.get("user_name"), rejection_reason, booking_id),
        )
        cur.execute(
            """
            INSERT INTO package_pause_audit (booking_id, action, performed_by, pause_date, reason, ip_address)
            VALUES (%s, 'PAUSE_REJECTED', %s, %s, %s, %s)
            """,
            (booking_id, session.get("user_name"), today_str, f"Rejected: {rejection_reason}", request.remote_addr or ""),
        )

    return jsonify({"success": True, "message": "Package pause request declined."})


def _finalize_checkout(booking_id, target_payment_status):
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        return jsonify({"success": False, "error": "Booking not found"}), 404

    current_phone = clean_phone(session.get("guest_phone") or session.get("phone") or session.get("pending_guest_phone") or "")
    is_owner = (
        str(session.get("pending_booking_id") or "") == str(booking_id)
        or (current_phone and clean_phone(booking.get("owner_phone")) == current_phone)
        or session.get("role") == "admin"
    )
    if not is_owner:
        return jsonify({"success": False, "error": "Unauthorized action"}), 403

    if not session.get("user_name"):
        owner_phone = clean_phone(booking.get("owner_phone") or session.get("pending_guest_phone") or "")
        owner_name = booking.get("owner_name") or session.get("pending_guest_name") or "Guest Swimmer"
        if owner_phone:
            acc = account_repo.get_or_create_guest_account(owner_phone, owner_name, email=booking.get("email") or "", mark_login=True)
            session.permanent = True
            session["user_name"] = acc["owner_name"]
            session["role"] = "guest"
            session["guest_phone"] = owner_phone
            session["phone"] = owner_phone
            session["account_id"] = acc["id"]
            session["id_number"] = acc.get("id_number") or ""

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET payment_status = %s,
                lifecycle_status = 'booked',
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (target_payment_status, booking_id),
        )

    session.pop("pending_booking_id", None)
    session.pop("pending_guest_name", None)
    session.pop("pending_guest_phone", None)

    try:
        mail_payload = {
            "id": booking_id,
            "booking_code": booking.get("booking_code"),
            "student": booking.get("student"),
            "date": booking.get("start_date"),
            "time": booking.get("time"),
            "fee": booking.get("fee"),
            "persons": booking.get("persons"),
            "package": booking.get("package"),
            "location": booking.get("location"),
            "email": booking.get("email"),
            "owner_name": booking.get("owner_name"),
            "owner_phone": booking.get("owner_phone"),
            "trainer_username": booking.get("trainer_username"),
        }
        send_booking_confirmation_email(mail_payload)
        send_booking_alert_email(mail_payload)
    except Exception as exc:
        print("Checkout confirmation email warning:", exc)

    return jsonify({"success": True, "redirect": "/my-bookings?booking_success=true"})


def confirm_paynow(booking_id):
    return _finalize_checkout(booking_id, "pending_verification")


def confirm_paylater(booking_id):
    return _finalize_checkout(booking_id, "pay_later")


def cancel_booking(booking_id):
    """Delete an unconfirmed draft booking and clear pending state."""
    booking = booking_repo.get_booking_by_id(booking_id)
    if booking:
        current_user = (session.get("user_name") or "").strip().lower()
        is_authorized = (
            str(session.get("pending_booking_id") or "") == str(booking_id)
            or (clean_phone(session.get("pending_guest_phone") or session.get("guest_phone") or "") == clean_phone(booking.get("owner_phone")))
            or (current_user and current_user in ((booking.get("owner_name") or "").lower(), (booking.get("created_by") or "").lower()))
            or session.get("role") == "admin"
            or booking.get("payment_status") == "unconfirmed"
        )
        if is_authorized:
            with db_cursor(commit=True) as cur:
                cur.execute("DELETE FROM bookings WHERE id = %s", (booking_id,))

    session.pop("pending_booking_id", None)
    session.pop("pending_guest_name", None)
    session.pop("pending_guest_phone", None)

    if _wants_ajax():
        return jsonify({"success": True, "redirect": url_for("index")})
    flash("Your pending booking was cancelled.", "info")
    return redirect(url_for("index"))


@login_required
def renew_booking():
    if session.get("role") == "trainer":
        flash("Trainer cannot renew bookings")
        return redirect(url_for("index"))

    booking_id = request.form.get("booking_id")
    start_date = request.form.get("start_date")
    if not booking_id or not start_date:
        flash("Missing required booking renewal parameters", "warning")
        return redirect(url_for("my_bookings_page"))

    original = booking_repo.get_booking_by_id(booking_id)
    if not original:
        flash("Original booking not found", "danger")
        return redirect(url_for("my_bookings_page"))

    package = original.get("package", "Single")
    if package.lower() == "demo":
        flash("Demo class is valid only once. Please select a regular package to continue training.", "warning")
        return redirect(f"/booking?renew={booking_id}&package=Monthly")

    ist_now = datetime.now(_IST).replace(tzinfo=None)
    try:
        selected_date = datetime.strptime(start_date, "%Y-%m-%d").date()
        if selected_date < ist_now.date():
            flash("Cannot book past dates", "warning")
            return redirect(url_for("my_bookings_page"))
    except ValueError:
        flash("Invalid start date", "warning")
        return redirect(url_for("my_bookings_page"))

    time_str = original.get("time", "")
    try:
        slot_time = datetime.strptime(time_str.split("-")[0].strip(), "%I:%M %p").time()
        if selected_date == ist_now.date() and datetime.combine(selected_date, slot_time) <= ist_now:
            flash(f"The slot time ({time_str}) for today has already passed.", "warning")
            return redirect(f"/booking?renew={booking_id}")
    except ValueError:
        flash("Invalid time format", "warning")
        return redirect(url_for("my_bookings_page"))

    selected_days = selected_date.strftime("%A") if package == "Single" else original.get("selected_days", "")
    if package == "Custom" and original.get("start_date") and original.get("end_date"):
        try:
            d0 = datetime.strptime(original["start_date"], "%Y-%m-%d").date()
            d1 = datetime.strptime(original["end_date"], "%Y-%m-%d").date()
            end_date_arg = (selected_date + timedelta(days=(d1 - d0).days)).strftime("%Y-%m-%d")
        except ValueError:
            end_date_arg = start_date
    else:
        end_date_arg = ""

    computed, err = _compute_package_dates_and_fee(
        package,
        start_date,
        end_date_arg,
        selected_days,
        int(original.get("persons") or 1),
        custom_fee=int(original.get("fee") or 0),
    )
    if err:
        flash(err, "warning")
        return redirect(url_for("my_bookings_page"))

    trainer_username = trainer_repo.resolve_canonical_username(original.get("trainer_username") or "asdf")
    if not trainer_username:
        flash("Assigned coach is no longer available for renewal. Please create a new booking.", "warning")
        return redirect(url_for("my_bookings_page"))
    location_str = (original.get("location") or "").strip()
    conflicts = booking_repo.check_slot_conflicts(
        trainer_username=trainer_username,
        start_date_str=computed["start_date"],
        end_date_str=computed["end_date"],
        selected_days=computed["selected_days"],
        time_str=time_str,
        location_str=location_str,
        account_id=original.get("account_id"),
        student_name=original.get("student") or "",
    )
    if conflicts["duplicate_error"] or conflicts["location_conflict"]:
        flash(conflicts["duplicate_error"] or conflicts["location_conflict"], "warning")
        return redirect(url_for("my_bookings_page"))
    if conflicts["group_swimmers"]:
        flash(f"You will swim along with a swimmer: {', '.join(conflicts['group_swimmers'])}", "info")

    new_id = generate_booking_id(original.get("student") or "swimmer", start_date, time_str)
    with db_cursor(commit=True) as cur:
        booking_code = generate_booking_code(cur)
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, location_id,
                trainer_username, created_by, start_date, end_date, package,
                selected_days, location_snapshot, session_time, persons, fee,
                payment_status, lifecycle_status
            ) VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                'unconfirmed', 'booked'
            )
            """,
            (
                new_id, booking_code, original["account_id"], original["student_id"], original.get("location_id"),
                trainer_username, session.get("user_name") or original.get("owner_name"),
                computed["start_date"], computed["end_date"], computed["package"],
                computed["selected_days"], location_str, time_str,
                int(original.get("persons") or 1), int(computed["fee"]),
            ),
        )

    return redirect(f"/payment_options/{new_id}")


def check_demo_eligibility():
    payload = get_payload()
    phone = clean_phone(payload.get("phone") or session.get("guest_phone") or session.get("phone") or "")
    name = (payload.get("name") or payload.get("student") or session.get("user_name") or "").strip()
    if not phone and not name:
        return jsonify({"eligible": True})
    used = booking_repo.has_used_demo(phone=phone or None, student_name=name or None)
    return jsonify({"eligible": not used})


def register_bookings_routes(app):
    """Register booking lifecycle & checkout routes (+ /api/v1 aliases)."""
    app.add_url_rule("/book", endpoint="book", view_func=book, methods=["POST"])
    app.add_url_rule("/api/v1/bookings", endpoint="api_v1_create_booking", view_func=book, methods=["POST"])
    app.add_url_rule("/api/check_demo_eligibility", endpoint="check_demo_eligibility", view_func=check_demo_eligibility, methods=["GET", "POST"])
    app.add_url_rule("/api/v1/bookings/demo-eligibility", endpoint="api_v1_demo_eligibility", view_func=check_demo_eligibility, methods=["GET", "POST"])
    app.add_url_rule("/edit/<booking_id>", endpoint="edit_booking", view_func=edit_booking)
    app.add_url_rule("/update/<booking_id>", endpoint="update_booking", view_func=update_booking, methods=["POST"])
    app.add_url_rule("/booking/pause", endpoint="pause_booking", view_func=pause_booking, methods=["POST"])
    app.add_url_rule("/booking/resume", endpoint="resume_booking", view_func=resume_booking, methods=["POST"])
    app.add_url_rule("/booking/approve_pause", endpoint="approve_pause", view_func=approve_pause, methods=["POST"])
    app.add_url_rule("/booking/reject_pause", endpoint="reject_pause", view_func=reject_pause, methods=["POST"])
    app.add_url_rule("/booking/confirm_paynow/<booking_id>", endpoint="confirm_paynow", view_func=confirm_paynow, methods=["POST"])
    app.add_url_rule("/booking/confirm_paylater/<booking_id>", endpoint="confirm_paylater", view_func=confirm_paylater, methods=["POST"])
    app.add_url_rule("/booking/cancel/<booking_id>", endpoint="cancel_booking", view_func=cancel_booking, methods=["GET", "POST"])
    app.add_url_rule("/booking/renew", endpoint="renew_booking", view_func=renew_booking, methods=["POST"])
