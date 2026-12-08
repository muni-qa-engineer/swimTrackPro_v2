"""Authentication, coach registration, OTP reset, and guest credential recovery routes."""

import base64
from datetime import datetime, timedelta, timezone
import random
import time
from flask import flash, jsonify, redirect, render_template, request, session, url_for

from core.cache import invalidate_cache
from core.config import Config
from core.db import db_cursor
from core.responses import get_payload
from core.security import check_rate_limit, clean_phone, hash_password, verify_password
from repositories import account_repo
from services.cloudinary_service import upload_image
from services.demo_service import DEMO_SWIMMER_ID, DEMO_SWIMMER_NAME, DEMO_SWIMMER_PHONE
from services.email_service import (
    send_coach_registration_admin_alert,
    send_coach_registration_email,
    send_email,
    send_email_sync,
)
from services.validation_service import validate_contact_number


def _mask_email(email):
    email = (email or "").strip()
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "*" * max(1, len(local) - 1) if local else "*"
    else:
        masked_local = local[:2] + "*" * min(5, len(local) - 2)
    return f"{masked_local}@{domain}"


def _encode_or_upload_image(file_storage, folder="swimtrackpro/coaches"):
    """Try Cloudinary upload first; fall back to compact base64 data URI."""
    url = upload_image(file_storage, folder=folder)
    if url:
        return url
    file_storage.seek(0)
    raw = file_storage.read()
    mime = getattr(file_storage, "mimetype", None) or "image/jpeg"
    b64 = base64.b64encode(raw).decode("utf-8")
    return f"data:{mime};base64,{b64}"


def _log_login_audit(role, identifier, account_id=None):
    try:
        with db_cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO login_audit (role, identifier, account_id) VALUES (%s, %s, %s)",
                (role, identifier, account_id),
            )
    except Exception as exc:
        print(f"Login audit warning ({role}):", exc)


def login():
    """Handle trainer, admin, and guest sign-in."""
    if request.method == "GET":
        if "user_name" in session:
            return redirect(url_for("index"))
        return redirect(url_for("index", login="true"))

    role = (request.form.get("role") or "guest").strip().lower()
    remember_me = request.form.get("remember_me") == "on"

    if role == "trainer":
        username = (request.form.get("name") or "").strip()
        password = request.form.get("password") or ""
        allowed, retry_after = check_rate_limit("login_trainer", username.lower(), max_requests=15, window_seconds=60)
        if not allowed:
            flash(f"Too many login attempts. Please wait {retry_after}s and try again.", "danger")
            return redirect(url_for("index", role="trainer"))

        try:
            with db_cursor(commit=True) as cur:
                cur.execute(
                    """
                    SELECT username, password_hash, name, is_approved, is_blocked, COALESCE(id_number, '')
                    FROM trainers
                    WHERE LOWER(username) = LOWER(%s)
                    """,
                    (username,),
                )
                row = cur.fetchone()
                if row:
                    t_user, stored_hash, t_name, is_approved, is_blocked, id_number = row
                    matched, needs_upgrade = verify_password(stored_hash, password)
                    if matched:
                        if is_blocked:
                            flash("Your account has been suspended by the administrator.", "danger")
                            return redirect(url_for("index", role="trainer"))
                        if not is_approved:
                            flash("Your trainer registration is pending admin approval.", "warning")
                            return redirect(url_for("index", role="trainer"))
                        if needs_upgrade:
                            cur.execute(
                                "UPDATE trainers SET password_hash = %s, updated_at = CURRENT_TIMESTAMP WHERE username = %s",
                                (hash_password(password), t_user),
                            )
                        cur.execute(
                            "SELECT COUNT(*) FROM login_audit WHERE role = 'trainer' AND LOWER(identifier) = LOWER(%s)",
                            (t_user,),
                        )
                        prior_logins = (cur.fetchone() or [0])[0] or 0
                        session.clear()
                        session.permanent = remember_me
                        session["user_name"] = t_name
                        session["role"] = "trainer"
                        session["trainer_username"] = t_user
                        session["id_number"] = id_number or ""
                        session["show_welcome_toast"] = True
                        session["welcome_is_first_login"] = (prior_logins == 0)
                        session["last_activity"] = int(time.time())
                        _log_login_audit("trainer", t_user)
                        return redirect(url_for("index"))
        except Exception as db_err:
            print("LOGIN DB ERROR (trainer):", db_err)
            flash("Unable to connect to the database. Please try again in a moment.", "danger")
            return redirect(url_for("index", role="trainer"))

        flash("Invalid trainer credentials")
        return redirect(url_for("index", role="trainer"))

    if role == "admin":
        username = (request.form.get("name") or "").strip()
        password = request.form.get("password") or ""
        allowed, retry_after = check_rate_limit("login_admin", username.lower(), max_requests=10, window_seconds=60)
        if not allowed:
            flash(f"Too many admin login attempts. Please wait {retry_after}s.", "danger")
            return redirect(url_for("index", role="admin"))

        if username == Config.ADMIN_USERNAME and password == Config.ADMIN_PASSWORD:
            prior_admin_logins = 1
            try:
                with db_cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM login_audit WHERE role = 'admin'")
                    prior_admin_logins = (cur.fetchone() or [0])[0] or 0
            except Exception:
                pass
            session.clear()
            session.permanent = remember_me
            session["user_name"] = "Admin"
            session["role"] = "admin"
            session["id_number"] = "STPA0001"
            session["show_welcome_toast"] = True
            session["welcome_is_first_login"] = (prior_admin_logins == 0)
            session["last_activity"] = int(time.time())
            _log_login_audit("admin", username)
            return redirect(url_for("index"))

        flash("Invalid admin credentials")
        return redirect(url_for("index", role="admin"))

    # Guest / Swimmer login (Name + 10-digit Mobile)
    name = (request.form.get("name") or "").strip()
    raw_phone = (request.form.get("phone") or "").strip()
    booking_id = (request.form.get("booking_id") or "").strip()

    if not name or not raw_phone:
        flash("Please enter all required fields.")
        return redirect(url_for("index", role="guest"))

    phone_clean = clean_phone(raw_phone)
    is_valid, phone_err = validate_contact_number(phone_clean)
    if not is_valid:
        flash(phone_err or "Invalid mobile number.", "danger")
        return redirect(url_for("index", role="guest"))

    allowed, retry_after = check_rate_limit("login_guest", phone_clean, max_requests=15, window_seconds=60)
    if not allowed:
        flash(f"Too many attempts. Please wait {retry_after}s and try again.", "danger")
        return redirect(url_for("index", role="guest"))

    try:
        existing = account_repo.get_guest_recovery_info(phone_clean)
        if existing["found"]:
            if existing["is_blocked"]:
                flash("Your account has been suspended by the administrator.", "danger")
                return redirect(url_for("index", role="guest"))
            if existing["username"].strip().lower() != name.strip().lower():
                flash("User already exists with this mobile number.")
                return redirect(url_for("index", role="guest"))

        acc = account_repo.get_or_create_guest_account(phone_clean, name, mark_login=True)
    except Exception as db_err:
        print("LOGIN DB ERROR (guest):", db_err)
        flash("Unable to connect to the database. Please try again in a moment.", "danger")
        return redirect(url_for("index", role="guest"))

    if booking_id:
        try:
            with db_cursor(commit=True) as cur:
                cur.execute(
                    "UPDATE bookings SET account_id = %s WHERE id = %s AND payment_status = 'unconfirmed'",
                    (acc["id"], booking_id),
                )
        except Exception as exc:
            print("Claim draft booking warning:", exc)

    session.clear()
    session.permanent = remember_me
    session["user_name"] = acc["owner_name"]
    session["role"] = "guest"
    session["guest_phone"] = phone_clean
    session["phone"] = phone_clean
    session["account_id"] = acc["id"]
    session["id_number"] = acc.get("id_number") or ""
    session["email"] = acc.get("email") or ""
    session["email_verified"] = bool(acc.get("email_verified"))
    is_first_guest = (
        int(acc.get("login_count") or 1) <= 1
        and acc.get("previous_login") is None
        and not bool(acc.get("tour_completed"))
    )
    session["show_welcome_toast"] = True
    session["welcome_is_first_login"] = is_first_guest
    session["last_activity"] = int(time.time())
    return redirect(url_for("index"))


def register_page():
    return render_template("registration.html")


def register_trainer():
    """Register a new swimming coach (pending admin approval)."""
    name = (request.form.get("name") or "").strip()
    username = (request.form.get("username") or "").strip().lower()
    password = request.form.get("password") or ""
    email = (request.form.get("email") or "").strip()
    raw_phone = (request.form.get("phone") or "").strip()
    raw_whatsapp = (request.form.get("whatsapp") or raw_phone).strip()
    experience = (request.form.get("experience") or "").strip()
    qualification = (request.form.get("qualification") or "").strip()
    is_working = (request.form.get("is_working") or "No").strip()
    currently_working = (request.form.get("currently_working") or "").strip()
    if is_working.lower() == "no" or not currently_working:
        currently_working = "Independent Coach" if is_working.lower() == "no" else currently_working
    residence_location = (request.form.get("residence_location") or "").strip()
    id_proof = (request.form.get("id_proof") or "").strip()
    consent_accepted = bool(request.form.get("consent_accepted"))

    if not all([name, username, password, email, raw_phone, residence_location, id_proof]):
        flash("Please complete all required coach registration fields.", "danger")
        return redirect(url_for("register_page"))

    phone = clean_phone(raw_phone)
    is_valid, phone_err = validate_contact_number(phone)
    if not is_valid:
        flash(phone_err or "Invalid mobile number.", "danger")
        return redirect(url_for("register_page"))

    whatsapp = clean_phone(raw_whatsapp) or phone

    id_proof_file = request.files.get("id_proof_file")
    qual_file = request.files.get("qualification_file")
    if not id_proof_file or not id_proof_file.filename:
        flash("Please upload an ID proof image.", "danger")
        return redirect(url_for("register_page"))
    if not qual_file or not qual_file.filename:
        flash("Please upload a Qualification / Certification document.", "danger")
        return redirect(url_for("register_page"))

    id_bytes = id_proof_file.read()
    if len(id_bytes) > 1048576:
        flash("ID proof image size must be less than 1 MB.", "danger")
        return redirect(url_for("register_page"))
    id_proof_file.seek(0)

    qual_bytes = qual_file.read()
    if len(qual_bytes) > 1048576:
        flash("Qualification certificate image size must be less than 1 MB.", "danger")
        return redirect(url_for("register_page"))
    qual_file.seek(0)

    id_proof_url = _encode_or_upload_image(id_proof_file, folder="swimtrackpro/coaches/id_proofs")
    qual_url = _encode_or_upload_image(qual_file, folder="swimtrackpro/coaches/qualifications")

    with db_cursor(commit=True) as cur:
        cur.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
        if cur.fetchone():
            flash("Trainer username already exists.", "danger")
            return redirect(url_for("register_page"))

        cur.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM trainers WHERE id_number LIKE 'STPC%'")
        max_id = cur.fetchone()[0] or 0
        id_number = f"STPC{max_id + 1:04d}"
        consent_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")

        cur.execute(
            """
            INSERT INTO trainers (
                username, password_hash, name, phone, email, whatsapp,
                experience, qualification, currently_working, residence_location,
                id_proof, id_proof_file, qualification_file,
                consent_accepted, consent_version, consent_accepted_at, consent_ip,
                rating, is_approved, is_blocked, id_number
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, 'v1.0', CURRENT_TIMESTAMP, %s,
                5.0, FALSE, FALSE, %s
            )
            """,
            (
                username, hash_password(password), name, phone, email, whatsapp,
                experience, qualification, currently_working, residence_location,
                id_proof, id_proof_url, qual_url,
                consent_accepted, consent_ip, id_number,
            ),
        )

    invalidate_cache("coaches:")
    coach_info = {
        "name": name,
        "username": username,
        "email": email,
        "phone": phone,
        "id_number": id_number,
        "experience": experience,
        "qualification": qualification,
        "residence_location": residence_location,
    }
    try:
        send_coach_registration_email(coach_info)
        send_coach_registration_admin_alert(coach_info)
    except Exception as exc:
        print("Coach registration email warning:", exc)

    flash("Trainer registered successfully! Your account is pending Super Admin approval before you can log in.")
    return redirect(url_for("index"))


def terms_agreement_page():
    return render_template("terms_agreement.html")


def forgot_password():
    """Coach password reset OTP request."""
    if request.method == "GET":
        return render_template("forgot_password.html")

    email = (request.form.get("email") or "").strip().lower()
    if not email:
        flash("Please enter an email address.", "danger")
        return redirect(url_for("forgot_password"))

    allowed, retry_after = check_rate_limit("coach_otp", email, max_requests=5, window_seconds=300)
    if not allowed:
        flash(f"Too many OTP requests. Please wait {retry_after}s.", "danger")
        return redirect(url_for("forgot_password"))

    with db_cursor(commit=True) as cur:
        cur.execute("SELECT username, name FROM trainers WHERE LOWER(email) = LOWER(%s)", (email,))
        trainer = cur.fetchone()
        if not trainer:
            flash("No trainer found with that email address.", "danger")
            return redirect(url_for("forgot_password"))

        otp = str(random.randint(100000, 999999))
        expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10)
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s) AND purpose = 'coach_reset'", (email,))
        cur.execute(
            "INSERT INTO password_reset_otps (email, otp, purpose, expires_at) VALUES (%s, %s, 'coach_reset', %s)",
            (email, otp, expires_at),
        )

    html = (
        f"<p>Hi {trainer[1]},</p>"
        f"<p>Your SwimTrackPro coach password reset OTP is: <strong>{otp}</strong></p>"
        f"<p>This OTP is valid for 10 minutes.</p>"
    )
    send_email("SwimTrackPro Coach Password Reset OTP", html, to_email=email, to_name=trainer[1])
    flash("An OTP has been sent to your email address.", "success")
    return render_template("verify_otp.html", email=email)


def verify_otp():
    """Verify coach password reset OTP and update password hash."""
    email = (request.form.get("email") or "").strip().lower()
    otp = (request.form.get("otp") or "").strip()
    new_password = request.form.get("new_password") or ""

    if not email or not otp or not new_password:
        flash("Missing required fields.", "danger")
        return render_template("verify_otp.html", email=email)

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT id FROM password_reset_otps
            WHERE LOWER(email) = LOWER(%s) AND otp = %s AND purpose = 'coach_reset' AND expires_at > CURRENT_TIMESTAMP
            ORDER BY id DESC LIMIT 1
            """,
            (email, otp),
        )
        row = cur.fetchone()
        if not row:
            flash("Invalid or expired OTP. Please request a new one.", "danger")
            return render_template("verify_otp.html", email=email)

        cur.execute(
            "UPDATE trainers SET password_hash = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(email) = LOWER(%s)",
            (hash_password(new_password), email),
        )
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s) AND purpose = 'coach_reset'", (email,))

    flash("Password reset successfully! You can now login with your new password.", "success")
    return redirect(url_for("index", role="trainer"))


def guest_forgot_details():
    return render_template("guest_forgot_details.html")


def guest_recovery_lookup():
    payload = get_payload()
    phone = clean_phone(payload.get("phone", ""))
    if len(phone) != 10:
        return jsonify({"success": False, "error": "Please enter a valid 10-digit mobile number."}), 400

    info = account_repo.get_guest_recovery_info(phone)
    if not info["found"]:
        return jsonify({"success": False, "found": False, "error": "No account found with this mobile number."}), 404
    if info["is_blocked"]:
        return jsonify({"success": False, "found": True, "is_blocked": True, "error": "This account is blocked. Please contact Support."}), 403

    has_email = bool(info["stored_email"] and "@" in info["stored_email"])
    return jsonify({
        "success": True,
        "found": True,
        "has_email": has_email,
        "masked_email": _mask_email(info["stored_email"]) if has_email else None,
    })


def guest_recovery_send_otp():
    payload = get_payload()
    phone = clean_phone(payload.get("phone", ""))
    submitted_email = (payload.get("email") or "").strip().lower()

    if len(phone) != 10:
        return jsonify({"success": False, "error": "Invalid 10-digit mobile number."}), 400

    allowed, retry_after = check_rate_limit("guest_recovery_otp", phone, max_requests=5, window_seconds=300)
    if not allowed:
        return jsonify({"success": False, "error": f"Too many OTP attempts. Wait {retry_after}s."}), 429

    info = account_repo.get_guest_recovery_info(phone)
    if not info["found"]:
        return jsonify({"success": False, "error": "No account found with this mobile number."}), 404
    if info["is_blocked"]:
        return jsonify({"success": False, "error": "This account is blocked. Contact Admin."}), 403

    stored_email = (info["stored_email"] or "").strip().lower()
    if stored_email and "@" in stored_email:
        if submitted_email and submitted_email != stored_email:
            return jsonify({"success": False, "error": "Entered email does not match the registered email for this mobile number."}), 400
        target_email = stored_email
        is_new_email = False
    else:
        if not submitted_email or "@" not in submitted_email or "." not in submitted_email.split("@")[-1]:
            return jsonify({"success": False, "error": "Please enter a valid email address to verify your account."}), 400
        target_email = submitted_email
        is_new_email = True

    otp = str(random.randint(100000, 999999))
    expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=10)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s) AND purpose = 'guest_recovery'", (target_email,))
        cur.execute(
            "INSERT INTO password_reset_otps (email, otp, purpose, expires_at) VALUES (%s, %s, 'guest_recovery', %s)",
            (target_email, otp, expires_at),
        )

    session["guest_recovery_pending"] = {
        "phone": phone,
        "email": target_email,
        "is_new_email": is_new_email,
    }

    html = (
        f"<p>Hi {info['username'] or 'Swimmer'},</p>"
        f"<p>Your SwimTrackPro account recovery OTP is: <strong>{otp}</strong></p>"
        f"<p>Valid for 10 minutes.</p>"
    )
    ok = bool(send_email_sync("SwimTrackPro Account Recovery OTP", html, to_email=target_email, to_name=info["username"] or "Swimmer"))
    if not ok:
        return jsonify({"success": False, "error": "Could not deliver OTP email right now. Please try again later."}), 500

    return jsonify({"success": True, "email_masked": _mask_email(target_email)})


def guest_recovery_verify_otp():
    payload = get_payload()
    phone = clean_phone(payload.get("phone", ""))
    otp = (payload.get("otp") or "").strip()
    pending = session.get("guest_recovery_pending") or {}
    target_email = (pending.get("email") or payload.get("email") or "").strip().lower()
    is_new_email = bool(pending.get("is_new_email"))

    if len(phone) != 10 or len(otp) != 6 or not target_email:
        return jsonify({"success": False, "error": "Mobile number, email context, and 6-digit OTP are required."}), 400

    info = account_repo.get_guest_recovery_info(phone)
    if not info["found"]:
        return jsonify({"success": False, "error": "Account not found."}), 404

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT id FROM password_reset_otps
            WHERE LOWER(email) = LOWER(%s) AND otp = %s AND purpose = 'guest_recovery' AND expires_at > CURRENT_TIMESTAMP
            ORDER BY id DESC LIMIT 1
            """,
            (target_email, otp),
        )
        if not cur.fetchone():
            return jsonify({"success": False, "error": "Invalid or expired OTP."}), 400
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s) AND purpose = 'guest_recovery'", (target_email,))

    email_saved_new = False
    if is_new_email or not info["stored_email"]:
        account_repo.set_verified_email(phone, target_email, fallback_name=info["username"])
        email_saved_new = True

    session.pop("guest_recovery_pending", None)
    swimmers_str = ", ".join(info["swimmers"]) if info["swimmers"] else "None yet"
    summary_html = (
        f"<p>Hi {info['username']},</p>"
        f"<p>Here are your recovered SwimTrackPro login details:</p>"
        f"<ul><li><strong>Registered Name:</strong> {info['username']}</li>"
        f"<li><strong>Mobile Number:</strong> {phone}</li>"
        f"<li><strong>Swimmer ID:</strong> {info['id_number'] or 'Assigned on next booking'}</li>"
        f"<li><strong>Swimmers:</strong> {swimmers_str}</li></ul>"
    )
    send_email("Your SwimTrackPro Login Details", summary_html, to_email=target_email, to_name=info["username"])

    return jsonify({
        "success": True,
        "email_saved_new": email_saved_new,
        "login_details": {
            "username": info["username"],
            "phone": phone,
            "id_number": info["id_number"],
            "swimmers": info["swimmers"],
            "email": target_email,
        },
    })


def guest_check_phone_status():
    payload = get_payload()
    phone = clean_phone(payload.get("phone", ""))
    if len(phone) != 10:
        return jsonify({"success": False, "status": "invalid", "error": "Invalid phone number."}), 400

    info = account_repo.get_guest_recovery_info(phone)
    if not info["found"]:
        return jsonify({"success": True, "status": "new", "exists": False})
    if info["is_blocked"]:
        return jsonify({"success": True, "status": "blocked", "exists": True, "is_blocked": True})
    return jsonify({
        "success": True,
        "status": "existing",
        "exists": True,
        "has_email": bool(info["stored_email"] and "@" in info["stored_email"]),
        "swimmers": info["swimmers"],
    })


def demo_swimmer_login():
    """Start an isolated, read-only Swimmer Demo Mode session without touching real DB records."""
    session.clear()
    session.permanent = False
    session["is_demo_mode"] = True
    session["user_name"] = DEMO_SWIMMER_NAME
    session["role"] = "guest"
    session["guest_phone"] = DEMO_SWIMMER_PHONE
    session["phone"] = DEMO_SWIMMER_PHONE
    session["id_number"] = DEMO_SWIMMER_ID
    session["email"] = "demo.swimmer@swimtrackpro.com"
    session["email_verified"] = True
    session["show_welcome_toast"] = True
    session["welcome_is_first_login"] = True
    session["last_activity"] = int(time.time())
    return redirect(url_for("index"))


def demo_swimmer_exit():
    """Exit Swimmer Demo Mode and return to landing page."""
    session.clear()
    flash("Exited Swimmer Demo Mode. Sign in with your mobile number anytime!", "info")
    return redirect(url_for("index"))


def register_authentication_routes(app):
    """Register authentication and recovery routes (+ canonical /pages and /api/v1 aliases)."""
    app.add_url_rule("/demo/swimmer", endpoint="demo_swimmer_login", view_func=demo_swimmer_login, methods=["GET", "POST"])
    app.add_url_rule("/demo/exit", endpoint="demo_swimmer_exit", view_func=demo_swimmer_exit, methods=["GET", "POST"])
    app.add_url_rule("/login", endpoint="login", view_func=login, methods=["GET", "POST"])
    app.add_url_rule("/pages/login", endpoint="pages_login", view_func=login, methods=["GET", "POST"])
    app.add_url_rule("/forgot-password", endpoint="forgot_password", view_func=forgot_password, methods=["GET", "POST"])
    app.add_url_rule("/pages/forgot-password", endpoint="pages_forgot_password", view_func=forgot_password, methods=["GET", "POST"])
    app.add_url_rule("/verify-otp", endpoint="verify_otp", view_func=verify_otp, methods=["POST"])
    app.add_url_rule("/register", endpoint="register_page", view_func=register_page, methods=["GET"])
    app.add_url_rule("/pages/register", endpoint="pages_register", view_func=register_page, methods=["GET"])
    app.add_url_rule("/register_trainer", endpoint="register_trainer", view_func=register_trainer, methods=["POST"])
    app.add_url_rule("/terms-agreement", endpoint="terms_agreement_page", view_func=terms_agreement_page, methods=["GET"])
    app.add_url_rule("/pages/terms-agreement", endpoint="pages_terms_agreement", view_func=terms_agreement_page, methods=["GET"])
    app.add_url_rule("/guest-forgot-details", endpoint="guest_forgot_details", view_func=guest_forgot_details, methods=["GET"])
    app.add_url_rule("/pages/guest-forgot-details", endpoint="pages_guest_forgot_details", view_func=guest_forgot_details, methods=["GET"])

    # Guest recovery & phone status APIs (+ /api/v1 aliases)
    app.add_url_rule("/api/guest/recovery/lookup", endpoint="guest_recovery_lookup", view_func=guest_recovery_lookup, methods=["POST"])
    app.add_url_rule("/api/v1/auth/recovery/lookup", endpoint="api_v1_recovery_lookup", view_func=guest_recovery_lookup, methods=["POST"])
    app.add_url_rule("/api/guest/recovery/send-otp", endpoint="guest_recovery_send_otp", view_func=guest_recovery_send_otp, methods=["POST"])
    app.add_url_rule("/api/v1/auth/recovery/send-otp", endpoint="api_v1_recovery_send_otp", view_func=guest_recovery_send_otp, methods=["POST"])
    app.add_url_rule("/api/guest/recovery/verify-otp", endpoint="guest_recovery_verify_otp", view_func=guest_recovery_verify_otp, methods=["POST"])
    app.add_url_rule("/api/v1/auth/recovery/verify-otp", endpoint="api_v1_recovery_verify_otp", view_func=guest_recovery_verify_otp, methods=["POST"])
    app.add_url_rule("/api/guest/check-phone-status", endpoint="guest_check_phone_status", view_func=guest_check_phone_status, methods=["GET", "POST"])
    app.add_url_rule("/api/v1/auth/check-phone", endpoint="api_v1_check_phone", view_func=guest_check_phone_status, methods=["GET", "POST"])
