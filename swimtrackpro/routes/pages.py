"""Core authenticated view page routes (Booking, My Bookings, Calendar, Payments)."""

import json
from flask import flash, redirect, render_template, request, session, url_for

from core.auth import login_required
from core.db import db_cursor
from core.security import clean_phone
from repositories import account_repo, booking_repo, trainer_repo
from services.dashboard_service import get_all_packages
from services.demo_service import get_demo_swimmer_bookings, get_demo_swimmer_locations, get_demo_swimmer_students, is_demo_session
from services.email_service import send_payment_reminder_email
from services.pricing_service import get_pricing_config_dict
from services.settings_service import get_setting


def sort_bookings_latest_active_first(bookings):
    return booking_repo.sort_bookings_latest_active_first(bookings)


def _bookings_for_session():
    if is_demo_session():
        return get_demo_swimmer_bookings()
    role = session.get("role", "guest")
    if role == "admin":
        return booking_repo.list_bookings_for_admin()
    if role == "trainer":
        trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
        return booking_repo.list_bookings_for_trainer(trainer_user)
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if acc:
        return booking_repo.list_bookings_for_guest(account_id=acc["id"])
    return []


def _current_guest_account():
    if is_demo_session() or session.get("role", "guest") != "guest":
        return None
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    return account_repo.find_account_by_phone(phone) if phone else None


@login_required
def booking_page():
    """Render booking form preloaded with coaches, packages, saved pool locations, and students."""
    current_role = session.get("role", "guest")
    current_user = session.get("user_name")
    acc = _current_guest_account()

    if is_demo_session():
        user_students = get_demo_swimmer_students()
        saved_locations = get_demo_swimmer_locations()
        location_suggestions = [loc["address"] for loc in saved_locations if loc.get("address")]
        has_used_demo = False
    elif current_role == "guest" and acc:
        user_students = account_repo.get_students_for_account(acc["id"])
        saved_locations = account_repo.get_locations_for_account(acc["id"])
        location_suggestions = [loc["address"] for loc in saved_locations if loc.get("address")]
        has_used_demo = booking_repo.has_used_demo(account_id=acc["id"])
    elif current_role in ("admin", "trainer"):
        # Coaches/admins booking on behalf of students see relevant students & locations
        bookings = _bookings_for_session()
        seen_names = set()
        user_students = []
        seen_locs = set()
        location_suggestions = []
        saved_locations = []
        for b in bookings:
            sname = (b.get("student") or "").strip()
            if sname and sname.lower() not in seen_names:
                seen_names.add(sname.lower())
                user_students.append({"name": sname, "skill_level": b.get("skill_level") or "Beginner"})
            loc = (b.get("location") or "").strip()
            if loc and loc.lower() not in seen_locs:
                seen_locs.add(loc.lower())
                location_suggestions.append(loc)
        has_used_demo = False
    else:
        user_students = []
        saved_locations = []
        location_suggestions = []
        has_used_demo = False

    renew_id = request.args.get("renew")
    renew_booking = booking_repo.get_booking_by_id(renew_id) if renew_id else None
    preselected_package = request.args.get("package") or (renew_booking.get("package") if renew_booking else "")

    trainers = trainer_repo.list_approved_coaches()
    packages = get_all_packages()

    return render_template(
        "booking.html",
        role=current_role,
        user_name=current_user,
        students=user_students,
        bookings=_bookings_for_session(),
        all_bookings=[],  # Conflict checks now use /api/v1/slots/check-conflict (no PII HTML dump)
        location_suggestions=location_suggestions,
        saved_locations=saved_locations,
        trainers=trainers,
        admin_phone=get_setting("trainer_phone", ""),
        renew_booking=renew_booking,
        packages=packages,
        preselected_package=preselected_package,
        packages_json=json.dumps(packages),
        pricing_config=get_pricing_config_dict(),
        has_used_demo=has_used_demo,
    )


@login_required
def my_bookings_page():
    """Render user/coach/admin booking cards sorted by active priority."""
    current_role = session.get("role", "guest")
    user_bookings = sort_bookings_latest_active_first(_bookings_for_session())
    trainer_map = trainer_repo.get_trainer_map()

    guest_reviews = {}
    if current_role == "guest":
        acc = _current_guest_account()
        if acc:
            with db_cursor() as cur:
                cur.execute(
                    """
                    SELECT LOWER(trainer_username), rating, comment
                    FROM coach_feedback
                    WHERE account_id = %s
                    """,
                    (acc["id"],),
                )
                for t_user, rating, comment in cur.fetchall():
                    if t_user:
                        guest_reviews[t_user] = {"rating": int(rating or 5), "comment": comment or ""}

    return render_template(
        "my_bookings.html",
        bookings=user_bookings,
        role=current_role,
        user_name=session.get("user_name"),
        account_holder_name=get_setting("account_holder_name", ""),
        trainer_phone=get_setting("trainer_phone", ""),
        upi_id=get_setting("upi_id", ""),
        trainer_map=trainer_map,
        guest_reviews=guest_reviews,
    )


@login_required
def calendar_page():
    """Render training session calendar."""
    return render_template(
        "calendar.html",
        bookings=_bookings_for_session(),
        role=session.get("role", "guest"),
        user_name=session.get("user_name"),
    )


@login_required
def payments_page():
    """Render payment ledger, UPI configuration, and coach payout summary."""
    current_role = session.get("role", "guest")
    user_bookings = sort_bookings_latest_active_first(_bookings_for_session())

    if current_role == "trainer":
        with db_cursor(commit=True) as cur:
            for b in user_bookings:
                if (
                    b.get("payment_status") in ("not_paid", "pay_later")
                    and not b.get("payment_reminder_sent")
                    and (b.get("email") or "").strip()
                ):
                    try:
                        send_payment_reminder_email(b)
                        cur.execute(
                            """
                            UPDATE bookings
                            SET payment_reminder_sent = TRUE, payment_reminder_sent_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                            """,
                            (b["id"],),
                        )
                        b["payment_reminder_sent"] = True
                    except Exception as exc:
                        print("Payment reminder email warning:", exc)

    paid_amount_total = 0
    pending_amount_total = 0
    not_paid_amount_total = 0
    calc_member_list = []
    calc_count_received = 0
    calc_count_pending = 0

    for b in user_bookings:
        fee = int(b.get("fee") or 0)
        ps = (b.get("payment_status") or "").lower()
        ls = (b.get("lifecycle_status") or "").lower()
        if ps == "unconfirmed" or ls == "cancelled":
            continue

        if ps == "paid":
            paid_amount_total += fee
            calc_count_received += 1
        elif ps == "pending_verification":
            pending_amount_total += fee
            calc_count_pending += 1
        else:
            not_paid_amount_total += fee
            calc_count_pending += 1

        calc_member_list.append({
            "booking_id": b["id"],
            "student": b.get("student") or b.get("owner_name") or "Swimmer",
            "package": b.get("package") or "",
            "fee": fee,
            "status": b.get("status") or ps,
            "is_paid": ps == "paid",
        })

    total_pending_amount = pending_amount_total + not_paid_amount_total
    trainer_payment_settings = None
    if current_role == "trainer":
        t = trainer_repo.get_trainer_by_username(session.get("trainer_username") or session.get("user_name"))
        if t:
            trainer_payment_settings = {
                "upi_id": t.get("upi_id") or "",
                "account_holder_name": t.get("account_holder_name") or "",
                "qr_code": t.get("qr_code") or "",
            }

    return render_template(
        "payments.html",
        bookings=user_bookings,
        role=current_role,
        user_name=session.get("user_name"),
        total_pending_amount=total_pending_amount,
        paid_amount_total=paid_amount_total,
        pending_amount_total=pending_amount_total,
        not_paid_amount_total=not_paid_amount_total,
        member_calculations=calc_member_list,
        calc_total_received=paid_amount_total,
        calc_total_pending=total_pending_amount,
        calc_grand_total=paid_amount_total + total_pending_amount,
        calc_count_all=len(calc_member_list),
        calc_count_received=calc_count_received,
        calc_count_pending=calc_count_pending,
        account_holder_name=get_setting("account_holder_name", ""),
        trainer_phone=get_setting("trainer_phone", ""),
        upi_id=get_setting("upi_id", ""),
        trainer_payment_settings=trainer_payment_settings,
    )


def payment_options_page(booking_id):
    """Render Pay Now / Pay Later checkout options for a newly created booking."""
    current_role = session.get("role", "guest")
    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking:
        flash("Booking not found.")
        return redirect(url_for("booking_page"))

    upi_id = get_setting("upi_id", "")
    account_holder_name = get_setting("account_holder_name", "")
    trainer_qr_code = ""

    trainer_username = (booking.get("trainer_username") or "").strip().lower()
    if trainer_username:
        t = trainer_repo.get_trainer_by_username(trainer_username)
        if t:
            if t.get("upi_id"):
                upi_id = t["upi_id"]
            if t.get("account_holder_name"):
                account_holder_name = t["account_holder_name"]
            if t.get("qr_code"):
                trainer_qr_code = t["qr_code"]

    return render_template(
        "payment_options.html",
        role=current_role,
        user_name=session.get("user_name") or session.get("pending_guest_name"),
        booking=booking,
        upi_id=upi_id,
        account_holder_name=account_holder_name,
        trainer_qr_code=trainer_qr_code,
    )


def register_page_routes(app, *, get_pg_connection=None, load_data=None):
    """Register main page views along with clean /pages/... aliases."""
    app.add_url_rule("/payment_options/<booking_id>", endpoint="payment_options_page", view_func=payment_options_page)
    app.add_url_rule("/pages/payment-options/<booking_id>", endpoint="pages_payment_options", view_func=payment_options_page)
    app.add_url_rule("/booking", endpoint="booking_page", view_func=booking_page)
    app.add_url_rule("/pages/booking", endpoint="pages_booking", view_func=booking_page)
    app.add_url_rule("/my-bookings", endpoint="my_bookings_page", view_func=my_bookings_page)
    app.add_url_rule("/pages/my-bookings", endpoint="pages_my_bookings", view_func=my_bookings_page)
    app.add_url_rule("/calendar", endpoint="calendar_page", view_func=calendar_page)
    app.add_url_rule("/pages/calendar", endpoint="pages_calendar", view_func=calendar_page)
    app.add_url_rule("/payments", endpoint="payments_page", view_func=payments_page)
    app.add_url_rule("/pages/payments", endpoint="pages_payments", view_func=payments_page)
