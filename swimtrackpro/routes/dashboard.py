"""Dashboard, landing page, coach confirmation, and guest favorite routes."""

from datetime import datetime, timedelta
from flask import flash, jsonify, redirect, render_template, session, url_for

from core.cache import get_cached
from core.db import db_cursor
from core.responses import get_payload
from core.security import clean_phone
from repositories import account_repo, booking_repo, notice_repo, trainer_repo
from services.cloudinary_service import get_images_in_folder
from services.demo_service import is_demo_session
from services.dashboard_service import (
    get_admin_dashboard_data,
    get_all_packages,
    get_guest_dashboard_data,
    get_trainer_dashboard_data,
)
from services.makeup_service import create_makeup_credit
from services.pricing_service import get_pricing_config_dict


def _get_homepage_carousel():
    def _load():
        with db_cursor(commit=True) as cur:
            cur.execute("SELECT id, image_url FROM homepage_carousel ORDER BY id ASC")
            rows = [
                r for r in cur.fetchall()
                if r[1] and ".onion/" not in r[1].lower()
            ]
            if not rows:
                cloud_urls = get_images_in_folder("swimtrackpro/admin_carousel")
                for url in cloud_urls:
                    cur.execute("INSERT INTO homepage_carousel (image_url) VALUES (%s) RETURNING id", (url,))
                    new_id = cur.fetchone()[0]
                    rows.append((new_id, url))
            return [{"id": r[0], "url": r[1], "image_url": r[1]} for r in rows]

    return get_cached("homepage_carousel", 60, _load)


def index():
    """Render public landing page or role-specific authenticated dashboard."""
    if "user_name" not in session:
        all_pkgs = get_all_packages()
        pkg = next(iter(all_pkgs.values()), None)
        return render_template(
            "login.html",
            pkg=pkg,
            coaches=trainer_repo.list_approved_coaches(),
            carousel_images=_get_homepage_carousel(),
            recent_reviews=trainer_repo.get_recent_reviews(limit=12),
            gallery_items=notice_repo.get_published_gallery_photos(limit=40),
            pricing_config=get_pricing_config_dict(),
        )

    role = session.get("role", "guest")
    current_user = session.get("user_name")
    trainer_user = session.get("trainer_username") or current_user
    current_phone = clean_phone(session.get("guest_phone", ""))

    # Validate active guest/trainer isn't blocked and keep auto-resumes up to date
    if role == "trainer":
        trainer = trainer_repo.get_trainer_by_username(trainer_user)
        if not trainer or trainer.get("is_blocked"):
            session.clear()
            flash("Your account access has been paused or removed. Contact Admin.", "danger")
            return redirect(url_for("index"))
    elif role == "guest" and current_phone:
        acc = account_repo.find_account_by_phone(current_phone)
        if acc and acc.get("is_blocked"):
            session.clear()
            flash("Your account has been temporarily blocked. Contact Admin.", "danger")
            return redirect(url_for("index"))

    booking_repo.auto_resume_expired_pauses()

    # One-time server-driven greeting flag set exclusively by POST /login
    show_welcome = bool(session.pop("show_welcome_toast", False))
    is_first_login = bool(session.pop("welcome_is_first_login", False)) if show_welcome else False
    display_name = (current_user or ("Coach" if role == "trainer" else "Swimmer")).strip().title()

    if role == "trainer":
        welcome_title = f"Welcome Coach {display_name}! 👋" if is_first_login else f"Welcome back, Coach {display_name}! 😊👋"
        welcome_subtitle = (
            "Take a quick 1-minute tour of your dashboard and menu."
            if is_first_login
            else "Ready for today's coaching sessions?"
        )
    elif role == "admin":
        welcome_title = f"Welcome {display_name}! 👋" if is_first_login else f"Welcome back, {display_name}! 😊👋"
        welcome_subtitle = "Super Admin Portal • Academy Operations"
    else:
        welcome_title = f"Welcome {display_name}! 👋" if is_first_login else f"Welcome back, {display_name}! 😊👋"
        welcome_subtitle = (
            "Take a quick 1-minute tour of your dashboard and menu."
            if is_first_login
            else "Ready for your next swim session?"
        )

    if role == "admin":
        context = get_admin_dashboard_data(current_user)
        context.setdefault("tour_completed", True)
        context.setdefault("login_count", 1)
        context["show_welcome"] = show_welcome
        context["is_first_login"] = is_first_login
        context["welcome_title"] = welcome_title
        context["welcome_subtitle"] = welcome_subtitle
        context["welcome_text"] = welcome_title
        return render_template("admin_dashboard.html", **context)

    if role == "trainer":
        context = get_trainer_dashboard_data(trainer_user)
        context.setdefault("tour_completed", True)
        context.setdefault("login_count", 1)
        context["show_welcome"] = show_welcome
        context["is_first_login"] = is_first_login
        context["welcome_title"] = welcome_title
        context["welcome_subtitle"] = welcome_subtitle
        context["welcome_text"] = welcome_title
        return render_template("trainer_dashboard.html", **context)

    context = get_guest_dashboard_data(current_user, current_phone)
    acc = None if is_demo_session() else (account_repo.find_account_by_phone(current_phone) if current_phone else None)
    if acc:
        context["tour_completed"] = bool(acc.get("tour_completed", False))
        context["login_count"] = int(acc.get("login_count") or 1)
        context["previous_login"] = acc.get("previous_login") or ""
    else:
        context.setdefault("tour_completed", False)
        context.setdefault("login_count", 1)
        context.setdefault("previous_login", "")
    context["show_welcome"] = show_welcome
    context["is_first_login"] = is_first_login
    context["welcome_title"] = welcome_title
    context["welcome_subtitle"] = welcome_subtitle
    context["welcome_text"] = welcome_title
    return render_template("guest_dashboard.html", **context)


def toggle_favorite_coach():
    """Bookmark or unbookmark a coach for the signed-in guest account."""
    if session.get("role") != "guest":
        return jsonify({"status": "error", "message": "Guest login required."}), 403

    payload = get_payload()
    trainer_username = trainer_repo.resolve_canonical_username(payload.get("trainer_username"))
    guest_phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    if not trainer_username or not guest_phone:
        return jsonify({"status": "error", "message": "Invalid trainer or phone."}), 400

    acc = account_repo.find_account_by_phone(guest_phone)
    if not acc:
        return jsonify({"status": "error", "message": "Account not found."}), 404

    with db_cursor(commit=True) as cur:
        cur.execute(
            "SELECT 1 FROM guest_favorites WHERE account_id = %s AND trainer_username = %s",
            (acc["id"], trainer_username),
        )
        exists = cur.fetchone() is not None
        if exists:
            cur.execute(
                "DELETE FROM guest_favorites WHERE account_id = %s AND trainer_username = %s",
                (acc["id"], trainer_username),
            )
            action = "removed"
        else:
            cur.execute(
                "INSERT INTO guest_favorites (account_id, trainer_username) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (acc["id"], trainer_username),
            )
            action = "added"

    return jsonify({"status": "success", "action": action})


def confirm_coach_session():
    """Confirm or mark missed a completed coach session date and issue makeup credit if missed."""
    if session.get("role") != "trainer":
        return jsonify({"success": False, "message": "Only coach can confirm session attendance."}), 403

    payload = get_payload()
    booking_id = (payload.get("booking_id") or "").strip()
    session_date = (payload.get("session_date") or "").strip()
    status_val = (payload.get("status") or "").strip().lower()

    if not booking_id or not session_date or status_val not in ("completed", "missed"):
        return jsonify({"success": False, "message": "Missing or invalid booking_id, session_date, or status."}), 400

    trainer_username = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT b.trainer_username, b.attended_sessions, s.student_name, b.end_date
            FROM bookings b
            JOIN students s ON s.id = b.student_id
            WHERE b.id = %s
            """,
            (booking_id,),
        )
        row = cur.fetchone()
        if not row:
            return jsonify({"success": False, "message": "Booking not found."}), 404

        assigned_trainer, attended_str, student_name, _end_date = row
        if (assigned_trainer or "").strip().lower() != trainer_username:
            return jsonify({"success": False, "message": "Not authorized for this booking."}), 403

        attended_list = [d.strip() for d in (attended_str or "").split(",") if d.strip()]
        if status_val == "completed":
            if session_date not in attended_list:
                attended_list.append(session_date)
                attended_list.sort()
            new_attended = ",".join(attended_list)
            cur.execute(
                """
                UPDATE bookings
                SET attended_sessions = %s,
                    lifecycle_status = CASE WHEN lifecycle_status = 'booked' THEN 'active' ELSE lifecycle_status END,
                    last_status_change = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (new_attended, booking_id),
            )
            msg = f"Marked {student_name}'s {session_date} session as Completed."
        else:
            if session_date in attended_list:
                attended_list.remove(session_date)
            new_attended = ",".join(attended_list)
            cur.execute("UPDATE bookings SET attended_sessions = %s WHERE id = %s", (new_attended, booking_id))
            create_makeup_credit(booking_id, session_date, notes=f"Missed session on {session_date} confirmed by coach")
            msg = f"Marked {student_name}'s {session_date} session as Missed (make-up credit added)."

    return jsonify({"success": True, "message": msg})


def get_coach_pending_confirmations():
    """Return pending session attendance confirmations for the signed-in coach."""
    if session.get("role") != "trainer":
        return jsonify({"success": False, "pending_confirmations": []}), 401
    context = get_trainer_dashboard_data(session.get("trainer_username") or session.get("user_name"))
    return jsonify({"success": True, "pending_confirmations": context.get("pending_confirmations", [])})


def complete_tour():
    """Persist first-time walkthrough completion on the guest account."""
    if "user_name" not in session:
        return jsonify({"success": False}), 401
    if is_demo_session():
        return jsonify({"success": True})

    guest_phone = clean_phone(session.get("guest_phone", ""))
    if session.get("role") == "guest" and guest_phone:
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE accounts SET tour_completed = TRUE WHERE phone = %s", (guest_phone,))
    return jsonify({"success": True})


def register_dashboard_routes(app):
    """Register dashboard and landing routes (root + /pages aliases)."""
    app.add_url_rule("/", endpoint="index", view_func=index)
    app.add_url_rule("/pages/home", endpoint="pages_home", view_func=index)
    app.add_url_rule("/pages/dashboard", endpoint="pages_dashboard", view_func=index)
    app.add_url_rule("/api/toggle_favorite_coach", endpoint="toggle_favorite_coach", view_func=toggle_favorite_coach, methods=["POST"])
    app.add_url_rule("/api/coach/confirm_session", endpoint="confirm_coach_session", view_func=confirm_coach_session, methods=["POST"])
    app.add_url_rule("/api/coach/pending_confirmations", endpoint="get_coach_pending_confirmations", view_func=get_coach_pending_confirmations, methods=["GET"])
    app.add_url_rule("/api/complete_tour", endpoint="complete_tour", view_func=complete_tour, methods=["POST"])
