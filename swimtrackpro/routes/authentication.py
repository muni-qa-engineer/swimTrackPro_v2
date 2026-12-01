"""Authentication routes with legacy URL and endpoint compatibility."""

import re
import secrets
from datetime import datetime, timedelta
from flask import flash, jsonify, redirect, request, render_template, session, url_for


def _clean_digits(val):
    return "".join(c for c in str(val or "") if c.isdigit())


def _mask_email(email):
    email = (email or "").strip()
    if "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "***" if local else "***"
    else:
        masked_local = local[:2] + ("*" * min(4, len(local) - 3)) + local[-1]
    return f"{masked_local}@{domain}"


def _lookup_guest_account_by_phone(cursor, raw_phone):
    """Look up a guest account across bookings, students, swimmer_profiles, and user_activity."""
    clean_10 = _clean_digits(raw_phone)[-10:]
    like_pat = f"%{clean_10}"

    def _matches_phone(p_val):
        s = str(p_val or "")
        if s.upper().startswith("ARCHIVED"):
            return False
        d = _clean_digits(s)
        return len(d) >= 10 and d[-10:] == clean_10

    is_blocked = False
    found = False
    primary_username = ""
    fallback_username = ""
    stored_email = ""
    id_number = ""
    swimmers = []
    seen_swimmers = set()

    # 1. Check students (owner_name & blocked status)
    cursor.execute(
        """
        SELECT owner_name, student_name, owner_phone, COALESCE(is_blocked, FALSE)
        FROM students
        WHERE (owner_phone = %s OR owner_phone LIKE %s)
          AND COALESCE(owner_phone, '') NOT LIKE 'ARCHIVED%%'
        """,
        (clean_10, like_pat),
    )
    for row in cursor.fetchall():
        if not _matches_phone(row[2]):
            continue
        found = True
        if row[3]:
            is_blocked = True
        o_name = (row[0] or "").strip()
        s_name = (row[1] or "").strip()
        if o_name and not primary_username:
            primary_username = o_name
        if s_name and s_name.lower() not in seen_swimmers:
            seen_swimmers.add(s_name.lower())
            swimmers.append(s_name)

    # 2. Check bookings (owner_name, student_name, email) - ignore abandoned unconfirmed drafts
    cursor.execute(
        """
        SELECT owner_name, student_name, email, owner_phone
        FROM bookings
        WHERE (owner_phone = %s OR owner_phone LIKE %s)
          AND COALESCE(owner_phone, '') NOT LIKE 'ARCHIVED%%'
          AND NOT (COALESCE(status, '') = 'unconfirmed' AND COALESCE(payment_request, '') = 'unconfirmed')
        ORDER BY id DESC
        """,
        (clean_10, like_pat),
    )
    for row in cursor.fetchall():
        if not _matches_phone(row[3]):
            continue
        found = True
        o_name = (row[0] or "").strip()
        s_name = (row[1] or "").strip()
        b_email = (row[2] or "").strip()
        if o_name and not primary_username:
            primary_username = o_name
        if s_name and s_name.lower() not in seen_swimmers:
            seen_swimmers.add(s_name.lower())
            swimmers.append(s_name)
        if b_email and "@" in b_email and not stored_email:
            stored_email = b_email

    # 3. Check swimmer_profiles (authoritative profile email if present)
    try:
        cursor.execute(
            """
            SELECT name, email, phone
            FROM swimmer_profiles
            WHERE phone = %s OR phone LIKE %s
            """,
            (clean_10, like_pat),
        )
        for row in cursor.fetchall():
            if not _matches_phone(row[2]):
                continue
            found = True
            p_name = (row[0] or "").strip()
            p_email = (row[1] or "").strip()
            if p_name and not fallback_username:
                fallback_username = p_name
            if p_email and "@" in p_email:
                stored_email = p_email
                break
    except Exception:
        pass

    # 4. Check user_activity (id_number & fallback guest username)
    cursor.execute(
        """
        SELECT user_name, id_number, phone
        FROM user_activity
        WHERE LOWER(role) = 'guest'
          AND (phone = %s OR phone LIKE %s)
        ORDER BY current_login DESC
        """,
        (clean_10, like_pat),
    )
    for row in cursor.fetchall():
        if not _matches_phone(row[2]):
            continue
        found = True
        u_name = (row[0] or "").strip()
        u_id = (row[1] or "").strip()
        if u_name and not fallback_username:
            fallback_username = u_name
        if u_id and not id_number:
            id_number = u_id

    username = primary_username or fallback_username
    if username:
        username = " ".join(w.capitalize() for w in username.split())

    return {
        "found": found,
        "is_blocked": is_blocked,
        "phone": clean_10,
        "username": username,
        "id_number": id_number,
        "swimmers": swimmers,
        "stored_email": stored_email,
    }


def register_authentication_routes(
    app,
    *,
    get_pg_connection,
    admin_username,
    admin_password,
):
    def login():
        # Handle browser navigating to /login directly — redirect to home
        if request.method == 'GET':
            return redirect(url_for('index'))

        role = (request.form.get("role") or "").lower()
        name = (request.form.get("name") or "").strip()
        password = (request.form.get("password") or "").strip()
        phone = (request.form.get("phone") or "").strip()
        remember_me = request.form.get("remember_me") in ("on", "true", "1")

        if role == "trainer":
            try:
                conn = get_pg_connection()
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT username, password, name, is_approved, is_blocked FROM trainers WHERE LOWER(username) = LOWER(%s)",
                    (name.lower(),)
                )
                trainer_row = cursor.fetchone()
                conn.close()
            except Exception as db_err:
                print("LOGIN DB ERROR (trainer):", db_err)
                flash("Unable to connect to the database. Please try again in a moment.", "danger")
                return redirect(url_for("index"))

            if trainer_row and trainer_row[1] == password:
                if trainer_row[4]:
                    flash("Your account has been suspended by the administrator.", "danger")
                    return redirect(url_for("index"))

                if not trainer_row[3]:
                    flash("Your trainer registration is pending admin approval.", "warning")
                    return redirect(url_for("index"))

                session["remember_me"] = remember_me
                session.permanent = remember_me
                session["user_name"] = trainer_row[2]
                session["role"] = "trainer"
                session["trainer_username"] = trainer_row[0]

                try:
                    conn = get_pg_connection()
                    cursor = conn.cursor()
                    cursor.execute("SELECT id_number FROM trainers WHERE username = %s", (trainer_row[0],))
                    id_row = cursor.fetchone()
                    if id_row and id_row[0]:
                        session["id_number"] = id_row[0]
                    else:
                        session["id_number"] = "STPC0000"
                    conn.close()
                except Exception as e:
                    pass

                try:
                    conn = get_pg_connection()
                    cursor = conn.cursor()
                    cursor.execute(
                        """SELECT id, current_login, 
                                  COALESCE(login_count, 0), 
                                  COALESCE(tour_completed, FALSE),
                                  previous_login 
                           FROM user_activity 
                           WHERE LOWER(user_name) = LOWER(%s) AND role = %s 
                           ORDER BY current_login DESC""",
                        (trainer_row[2], "trainer")
                    )
                    rows = cursor.fetchall()
                    if rows:
                        act_row = rows[0]
                        prev_count = act_row[2] or 0
                        is_tour_done = bool(act_row[3])
                        has_prev_login = act_row[4] is not None
                        is_first = (prev_count == 0 and not is_tour_done) or (not has_prev_login and not is_tour_done)
                        session["is_first_login"] = is_first
                        cursor.execute(
                            """UPDATE user_activity 
                               SET previous_login = COALESCE(previous_login, current_login), 
                                   current_login = CURRENT_TIMESTAMP, 
                                   phone = %s,
                                   login_count = COALESCE(login_count, 0) + 1 
                               WHERE id = %s""",
                            ("", act_row[0])
                        )
                        if len(rows) > 1:
                            duplicate_ids = tuple([r[0] for r in rows[1:]])
                            cursor.execute("DELETE FROM user_activity WHERE id IN %s", (duplicate_ids,))
                    else:
                        session["is_first_login"] = True
                        cursor.execute(
                            """INSERT INTO user_activity 
                               (user_name, phone, role, current_login, previous_login, login_count, tour_completed) 
                               VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, 1, FALSE)""",
                            (trainer_row[2], "", "trainer")
                        )
                    conn.commit()
                    conn.close()
                except Exception as db_err:
                    print("LOGIN DB ERROR (trainer activity):", db_err)
                    # Activity log failure should not block trainer login
                return redirect(url_for("index"))

            flash("Invalid trainer credentials")
            return redirect(url_for("index", role="trainer"))

        if role == "admin":
            if name == admin_username and password == admin_password:
                session["remember_me"] = remember_me
                session.permanent = remember_me
                session["user_name"] = "Super Admin"
                session["role"] = "admin"
                session["admin_username"] = "admin"

                try:
                    conn = get_pg_connection()
                    cursor = conn.cursor()
                    cursor.execute("SELECT id_number FROM trainers WHERE LOWER(username) = LOWER(%s)", (admin_username,))
                    id_row = cursor.fetchone()
                    if id_row and id_row[0]:
                        session["id_number"] = id_row[0]
                    else:
                        session["id_number"] = "STPA0001"
                except Exception as e:
                    pass

                try:
                    conn = get_pg_connection()
                    cursor = conn.cursor()
                    cursor.execute(
                        "SELECT id, current_login FROM user_activity WHERE LOWER(user_name) = 'super admin' AND role = 'admin' ORDER BY current_login DESC"
                    )
                    rows = cursor.fetchall()
                    if rows:
                        act_row = rows[0]
                        cursor.execute(
                            "UPDATE user_activity SET previous_login = %s, current_login = CURRENT_TIMESTAMP, phone = %s WHERE id = %s",
                            (act_row[1], "", act_row[0])
                        )
                        if len(rows) > 1:
                            duplicate_ids = tuple([r[0] for r in rows[1:]])
                            cursor.execute("DELETE FROM user_activity WHERE id IN %s", (duplicate_ids,))
                    else:
                        cursor.execute(
                            "INSERT INTO user_activity (user_name, phone, role, current_login, previous_login) VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL)",
                            ("Super Admin", "", "admin")
                        )
                    conn.commit()
                    conn.close()
                except Exception as db_err:
                    print("LOGIN DB ERROR (admin activity):", db_err)
                # Still allow login even if activity log fails
                return redirect(url_for("index"))

            flash("Invalid admin credentials")
            return redirect(url_for("index", role="admin"))

        if role == "guest" and name:
            normalized_name = name.lower()
            phone = "".join(character for character in phone if character.isdigit())

            from services.validation_service import validate_contact_number
            is_valid_phone, phone_err = validate_contact_number(phone)
            if not is_valid_phone:
                flash(phone_err, "danger")
                return redirect(url_for("index"))

            try:
                conn = get_pg_connection()
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT owner_name
                    FROM students
                    WHERE owner_phone = %s

                    UNION

                    SELECT owner_name
                    FROM bookings
                    WHERE owner_phone = %s

                    LIMIT 1
                    """,
                    (phone, phone),
                )
                existing_row = cursor.fetchone()
                conn.close()
            except Exception as db_err:
                print("LOGIN DB ERROR (guest lookup):", db_err)
                flash("Unable to connect to the database. Please try again in a moment.", "danger")
                return redirect(url_for("index"))

            try:
                conn = get_pg_connection()
                cursor = conn.cursor()
                cursor.execute("SELECT is_blocked FROM students WHERE owner_phone = %s LIMIT 1", (phone,))
                block_row = cursor.fetchone()
                conn.close()
                if block_row and block_row[0]:
                    flash("Your account has been suspended by the administrator.", "danger")
                    return redirect(url_for("index"))
            except Exception as e:
                print("LOGIN DB ERROR (guest block check):", e)

            if existing_row:
                existing_name = (existing_row[0] or "").strip()
                if existing_name.lower() != normalized_name:
                    flash("User already exists with this mobile number.")
                    return redirect(url_for("index"))
                display_name = existing_name
            else:
                display_name = name

            if display_name:
                display_name = ' '.join(w.capitalize() for w in str(display_name).strip().split())

            session["remember_me"] = remember_me
            session.permanent = remember_me
            session["role"] = "guest"
            session["user_name"] = display_name
            session["phone"] = phone

            try:
                conn = get_pg_connection()
                cursor = conn.cursor()
                cursor.execute(
                    """SELECT id, current_login, id_number, 
                              COALESCE(login_count, 0), 
                              COALESCE(tour_completed, FALSE),
                              previous_login 
                       FROM user_activity 
                       WHERE LOWER(user_name) = LOWER(%s) AND role = %s 
                       ORDER BY current_login DESC""",
                    (normalized_name, "guest")
                )
                rows = cursor.fetchall()
                if rows:
                    act_row = rows[0]
                    session["id_number"] = act_row[2] or "STPS0000"
                    prev_count = act_row[3] or 0
                    is_tour_done = bool(act_row[4])
                    has_prev_login = act_row[5] is not None
                    is_first = (prev_count == 0 and not is_tour_done) or (not has_prev_login and not is_tour_done)
                    session["is_first_login"] = is_first
                    cursor.execute(
                        """UPDATE user_activity 
                           SET previous_login = COALESCE(previous_login, current_login), 
                               current_login = CURRENT_TIMESTAMP, 
                               phone = %s,
                               login_count = COALESCE(login_count, 0) + 1 
                           WHERE id = %s""",
                        (phone, act_row[0])
                    )
                    if len(rows) > 1:
                        duplicate_ids = tuple([r[0] for r in rows[1:]])
                        cursor.execute("DELETE FROM user_activity WHERE id IN %s", (duplicate_ids,))
                else:
                    cursor.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM user_activity WHERE id_number LIKE 'STPS%'")
                    max_guest_val = cursor.fetchone()[0] or 0
                    new_id_number = f"STPS{max_guest_val + 1:04d}"
                    session["id_number"] = new_id_number
                    session["is_first_login"] = True

                    cursor.execute(
                        """INSERT INTO user_activity 
                           (user_name, phone, role, current_login, previous_login, id_number, login_count, tour_completed) 
                           VALUES (%s, %s, %s, CURRENT_TIMESTAMP, NULL, %s, 1, FALSE)""",
                        (display_name, phone, "guest", new_id_number)
                    )
                conn.commit()
                conn.close()
            except Exception as db_err:
                print("LOGIN DB ERROR (guest activity):", db_err)
                # Activity log failure should not block login

            booking_id = (request.form.get("booking_id") or "").strip()
            if booking_id:
                try:
                    conn = get_pg_connection()
                    cursor = conn.cursor()
                    cursor.execute(
                        "UPDATE bookings SET owner_phone = %s, owner_name = %s, created_by = %s WHERE id = %s",
                        (phone, display_name, display_name, booking_id)
                    )
                    cursor.execute(
                        "UPDATE students SET owner_phone = %s WHERE LOWER(owner_name) = LOWER(%s) AND owner_phone = 'unconfirmed'",
                        (phone, normalized_name)
                    )
                    conn.commit()
                    conn.close()
                    return redirect(f"/payment_options/{booking_id}")
                except Exception as e:
                    print("Error updating booking/student owner after guest login:", e)

            return redirect(url_for("index"))

        flash("Please enter all required fields.")
        return redirect(url_for("index", role=role))

    def register_page():
        return render_template("registration.html")

    def register_trainer():
        username = (request.form.get("username") or "").strip()
        password = (request.form.get("password") or "").strip()
        name = (request.form.get("name") or "").strip()
        phone = (request.form.get("phone") or "").strip()
        email = (request.form.get("email") or "").strip()
        experience = (request.form.get("experience") or "").strip()
        qualification = (request.form.get("qualification") or "").strip()
        currently_working = (request.form.get("currently_working") or "").strip()
        residence_location = (request.form.get("residence_location") or "").strip()
        id_proof = (request.form.get("id_proof") or "").strip()
        whatsapp = (request.form.get("whatsapp") or "").strip()
        consent_accepted = request.form.get("consent_accepted") == "on"

        id_proof_file = request.files.get("id_proof_file")
        if not id_proof_file or id_proof_file.filename == "":
            flash("Please upload an ID proof image.")
            return redirect(url_for("register_page"))

        qualification_file = request.files.get("qualification_file")
        if not qualification_file or qualification_file.filename == "":
            flash("Please upload a Qualification / Certification document.")
            return redirect(url_for("register_page"))

        # Validate file sizes (< 1 MB)
        import os
        id_proof_file.seek(0, os.SEEK_END)
        file_size = id_proof_file.tell()
        id_proof_file.seek(0)
        if file_size > 1024 * 1024:
            flash("ID proof image size must be less than 1 MB.")
            return redirect(url_for("register_page"))

        qualification_file.seek(0, os.SEEK_END)
        qual_file_size = qualification_file.tell()
        qualification_file.seek(0)
        if qual_file_size > 1024 * 1024:
            flash("Qualification certificate image size must be less than 1 MB.")
            return redirect(url_for("register_page"))

        from werkzeug.utils import secure_filename
        clean_name = secure_filename(name) or "coach"
        clean_id_proof = secure_filename(id_proof) or "id"
        orig_filename = secure_filename(id_proof_file.filename) or "image.png"
        saved_filename = f"{clean_name}_{clean_id_proof}_{orig_filename}"

        upload_dir = os.path.join("static", "uploads", "id_proofs")
        os.makedirs(upload_dir, exist_ok=True)
        id_proof_file.save(os.path.join(upload_dir, saved_filename))

        clean_qual = secure_filename(qualification) or "cert"
        orig_qual_filename = secure_filename(qualification_file.filename) or "certificate.png"
        saved_qual_filename = f"{clean_name}_{clean_qual}_{orig_qual_filename}"

        qual_upload_dir = os.path.join("static", "uploads", "qualifications")
        os.makedirs(qual_upload_dir, exist_ok=True)
        qualification_file.save(os.path.join(qual_upload_dir, saved_qual_filename))

        import random
        rating = round(random.uniform(4.5, 5.0), 1)

        conn = get_pg_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s)", (username.lower(),))
        if cursor.fetchone():
            conn.close()
            flash("Trainer username already exists.")
            return redirect(url_for("register_page"))

        from datetime import datetime
        consent_version = "v1.0"
        consent_accepted_at = datetime.now()
        consent_ip = request.remote_addr or ""

        cursor.execute("SELECT MAX(CAST(SUBSTRING(id_number FROM 5) AS INTEGER)) FROM trainers WHERE id_number LIKE 'STPC%'")
        max_coach_val = cursor.fetchone()[0] or 0
        new_id_number = f"STPC{max_coach_val + 1:04d}"

        cursor.execute(
            """
            INSERT INTO trainers (username, password, name, phone, email, experience, qualification, currently_working, residence_location, id_proof, consent_accepted, rating, is_approved, whatsapp, consent_version, consent_accepted_at, consent_ip, id_number, id_proof_file, qualification_file)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (username.lower(), password, name, phone, email, experience, qualification, currently_working, residence_location, id_proof, True, rating, False, whatsapp, consent_version, consent_accepted_at, consent_ip, new_id_number, saved_filename, saved_qual_filename)
        )
        conn.commit()
        conn.close()

        try:
            from services.email_service import (
                send_coach_registration_email,
                send_coach_registration_admin_alert,
            )
            coach_info = {
                "name": name,
                "username": username.lower(),
                "phone": phone,
                "email": email,
                "experience": experience,
                "qualification": qualification,
                "currently_working": currently_working,
                "residence_location": residence_location,
                "id_proof": id_proof,
                "id_number": new_id_number,
                "id_proof_file": saved_filename,
                "qualification_file": saved_qual_filename,
            }
            send_coach_registration_email(coach_info)
            send_coach_registration_admin_alert(coach_info)
        except Exception as mail_err:
            print("Coach registration email trigger error:", mail_err)

        flash("Trainer registered successfully! Your account is pending Super Admin approval before you can log in.")
        return redirect(url_for("index"))

    def terms_agreement_page():
        return render_template("terms_agreement.html")

    def forgot_password():
        if request.method == "GET":
            return render_template("forgot_password.html")
            
        email = (request.form.get("email") or "").strip()
        if not email:
            flash("Please enter an email address.", "danger")
            return redirect(url_for("forgot_password"))
            
        conn = get_pg_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT username, name FROM trainers WHERE email = %s", (email,))
        trainer = cursor.fetchone()
        
        if not trainer:
            conn.close()
            flash("No trainer found with that email address.", "danger")
            return redirect(url_for("forgot_password"))
            
        import random
        from datetime import datetime, timedelta
        from services.email_service import send_email
        
        otp = str(random.randint(100000, 999999))
        expires_at = datetime.now() + timedelta(minutes=10)
        
        cursor.execute(
            "INSERT INTO password_reset_otps (email, otp, expires_at) VALUES (%s, %s, %s)",
            (email, otp, expires_at)
        )
        conn.commit()
        conn.close()
        
        html_content = f"""
        <h2>SwimTrack Password Reset</h2>
        <p>Hi {trainer[1]},</p>
        <p>You requested a password reset. Your OTP is: <strong>{otp}</strong></p>
        <p>This OTP will expire in 10 minutes.</p>
        <p>If you did not request this, please ignore this email.</p>
        """
        
        send_email(
            subject="SwimTrack Password Reset OTP",
            html_content=html_content,
            to_email=email,
            to_name=trainer[1]
        )
        
        flash("An OTP has been sent to your email address.", "success")
        return render_template("verify_otp.html", email=email)

    def verify_otp():
        email = (request.form.get("email") or "").strip()
        otp = (request.form.get("otp") or "").strip()
        new_password = (request.form.get("new_password") or "").strip()
        
        if not email or not otp or not new_password:
            flash("Missing required fields.", "danger")
            if email:
                return render_template("verify_otp.html", email=email)
            return redirect(url_for("forgot_password"))
            
        conn = get_pg_connection()
        cursor = conn.cursor()
        
        from datetime import datetime
        cursor.execute(
            "SELECT id FROM password_reset_otps WHERE email = %s AND otp = %s AND expires_at > %s ORDER BY created_at DESC LIMIT 1",
            (email, otp, datetime.now())
        )
        valid_otp = cursor.fetchone()
        
        if not valid_otp:
            conn.close()
            flash("Invalid or expired OTP. Please request a new one.", "danger")
            return render_template("verify_otp.html", email=email)
            
        cursor.execute("UPDATE trainers SET password = %s WHERE email = %s", (new_password, email))
        cursor.execute("DELETE FROM password_reset_otps WHERE email = %s", (email,))
        conn.commit()
        conn.close()
        
        flash("Password reset successfully! You can now login with your new password.", "success")
        return redirect(url_for("login"))

    def guest_forgot_details():
        return render_template("guest_forgot_details.html")

    def _get_json_or_form():
        return request.get_json(silent=True) or request.form

    def guest_recovery_lookup():
        payload = _get_json_or_form()
        raw_phone = (payload.get("phone") or "").strip()
        clean_phone = _clean_digits(raw_phone)

        from services.validation_service import validate_contact_number
        is_valid_phone, phone_err = validate_contact_number(clean_phone)
        if not is_valid_phone:
            return jsonify({"success": False, "error": phone_err}), 400

        conn = get_pg_connection()
        cursor = conn.cursor()
        try:
            account = _lookup_guest_account_by_phone(cursor, clean_phone)
        finally:
            conn.close()

        if account["is_blocked"]:
            return jsonify({
                "success": False,
                "error": "Your account has been suspended by the administrator.",
            }), 403

        if not account["found"]:
            return jsonify({
                "success": False,
                "found": False,
                "error": "No existing account or booking found with this mobile number. You can sign in as a new guest or book a session.",
            }), 404

        stored_email = account["stored_email"]
        return jsonify({
            "success": True,
            "found": True,
            "has_email": bool(stored_email),
            "masked_email": _mask_email(stored_email) if stored_email else None,
        })

    def guest_recovery_send_otp():
        payload = _get_json_or_form()
        raw_phone = (payload.get("phone") or "").strip()
        clean_phone = _clean_digits(raw_phone)
        email = (payload.get("email") or "").strip()

        from services.validation_service import validate_contact_number
        is_valid_phone, phone_err = validate_contact_number(clean_phone)
        if not is_valid_phone:
            return jsonify({"success": False, "error": phone_err}), 400

        if not email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return jsonify({"success": False, "error": "Please enter a valid email address."}), 400

        conn = get_pg_connection()
        cursor = conn.cursor()
        try:
            account = _lookup_guest_account_by_phone(cursor, clean_phone)
            if account["is_blocked"]:
                return jsonify({
                    "success": False,
                    "error": "Your account has been suspended by the administrator.",
                }), 403

            if not account["found"]:
                return jsonify({
                    "success": False,
                    "error": "No existing account or booking found with this mobile number.",
                }), 404

            stored_email = account["stored_email"]
            if stored_email and email.lower() != stored_email.lower():
                return jsonify({
                    "success": False,
                    "error": f"This phone number is already linked to {_mask_email(stored_email)}. Please enter your registered email address to receive the OTP.",
                }), 400

            target_email = stored_email or email
            now_dt = datetime.now()
            cooldown_cutoff = now_dt + timedelta(minutes=9, seconds=30)
            cursor.execute(
                """
                SELECT id FROM password_reset_otps
                WHERE LOWER(email) = LOWER(%s) AND expires_at > %s
                ORDER BY created_at DESC LIMIT 1
                """,
                (target_email, cooldown_cutoff),
            )
            if cursor.fetchone():
                return jsonify({
                    "success": False,
                    "error": "An OTP was just sent. Please wait 30 seconds before requesting another one.",
                }), 429

            otp = str(secrets.randbelow(900000) + 100000)
            expires_at = now_dt + timedelta(minutes=10)

            cursor.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s)", (target_email,))
            cursor.execute(
                "INSERT INTO password_reset_otps (email, otp, expires_at) VALUES (%s, %s, %s)",
                (target_email, otp, expires_at),
            )
            conn.commit()
        finally:
            conn.close()

        from services.email_service import send_email

        html_content = f"""
        <div style="font-family: Arial, sans-serif; max-width: 520px; margin: auto; padding: 24px; background: #0f172a; color: #f8fafc; border-radius: 12px;">
            <h2 style="color: #06b6d4; margin-top: 0;">SwimTrackPro Email Verification</h2>
            <p>Hi Swimmer,</p>
            <p>Use the 6-digit OTP below to verify your email and retrieve your Guest Login details:</p>
            <div style="font-size: 28px; font-weight: bold; letter-spacing: 6px; text-align: center; background: #1e293b; color: #38bdf8; padding: 14px; border-radius: 8px; margin: 16px 0;">
                {otp}
            </div>
            <p style="font-size: 13px; color: #94a3b8;">This OTP will expire in 10 minutes. If you did not request this, you can safely ignore this email.</p>
        </div>
        """

        send_email(
            subject="SwimTrackPro Guest Login Verification OTP",
            html_content=html_content,
            to_email=target_email,
            to_name=account["username"] or "Guest Swimmer",
        )

        return jsonify({
            "success": True,
            "email_masked": _mask_email(target_email),
            "email_already_in_db": bool(stored_email),
            "message": f"A 6-digit verification OTP has been sent to {_mask_email(target_email)}.",
        })

    def guest_recovery_verify_otp():
        payload = _get_json_or_form()
        raw_phone = (payload.get("phone") or "").strip()
        clean_phone = _clean_digits(raw_phone)
        email = (payload.get("email") or "").strip()
        otp = (payload.get("otp") or "").strip()

        from services.validation_service import validate_contact_number
        is_valid_phone, phone_err = validate_contact_number(clean_phone)
        if not is_valid_phone:
            return jsonify({"success": False, "error": phone_err}), 400

        if not email or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return jsonify({"success": False, "error": "Please enter a valid email address."}), 400

        if not re.match(r"^\d{6}$", otp):
            return jsonify({"success": False, "error": "Please enter a valid 6-digit OTP."}), 400

        conn = get_pg_connection()
        cursor = conn.cursor()
        try:
            account = _lookup_guest_account_by_phone(cursor, clean_phone)
            if account["is_blocked"]:
                return jsonify({
                    "success": False,
                    "error": "Your account has been suspended by the administrator.",
                }), 403

            if not account["found"]:
                return jsonify({
                    "success": False,
                    "error": "No existing account or booking found with this mobile number.",
                }), 404

            stored_email = account["stored_email"]
            if stored_email and email.lower() != stored_email.lower():
                return jsonify({
                    "success": False,
                    "error": f"This phone number is linked to {_mask_email(stored_email)}. Please verify with that email.",
                }), 400

            target_email = stored_email or email
            cursor.execute(
                """
                SELECT id FROM password_reset_otps
                WHERE LOWER(email) = LOWER(%s) AND otp = %s AND expires_at > %s
                ORDER BY created_at DESC LIMIT 1
                """,
                (target_email, otp, datetime.now()),
            )
            valid_otp = cursor.fetchone()
            if not valid_otp:
                return jsonify({
                    "success": False,
                    "error": "Invalid or expired OTP. Please check the code or request a new one.",
                }), 400

            # Consume OTPs for this email
            cursor.execute("DELETE FROM password_reset_otps WHERE LOWER(email) = LOWER(%s)", (target_email,))

            # Save / verify email in swimmer_profiles and backfill missing booking emails
            clean_10 = account["phone"]
            like_pat = f"%{clean_10}"
            cursor.execute(
                """
                INSERT INTO swimmer_profiles (phone, name, email, email_verified, phone_verified, updated_at)
                VALUES (%s, %s, %s, TRUE, TRUE, CURRENT_TIMESTAMP)
                ON CONFLICT (phone) DO UPDATE SET
                    email = COALESCE(NULLIF(TRIM(swimmer_profiles.email), ''), EXCLUDED.email),
                    name = COALESCE(NULLIF(TRIM(swimmer_profiles.name), ''), EXCLUDED.name),
                    email_verified = TRUE,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (clean_10, account["username"], target_email),
            )

            cursor.execute(
                """
                UPDATE bookings
                SET email = %s
                WHERE (owner_phone = %s OR owner_phone LIKE %s)
                  AND COALESCE(owner_phone, '') NOT LIKE 'ARCHIVED%%'
                  AND (email IS NULL OR TRIM(email) = '')
                """,
                (target_email, clean_10, like_pat),
            )
            conn.commit()
        finally:
            conn.close()

        from services.email_service import send_email

        swimmers_str = ", ".join(account["swimmers"]) if account["swimmers"] else "None linked yet"
        id_row_html = (
            f"<tr><td style='padding:6px 0; color:#94a3b8;'>Digital ID</td><td style='padding:6px 0; font-weight:bold; color:#38bdf8;'>{account['id_number']}</td></tr>"
            if account["id_number"]
            else ""
        )
        details_html = f"""
        <div style="font-family: Arial, sans-serif; max-width: 540px; margin: auto; padding: 24px; background: #0f172a; color: #f8fafc; border-radius: 12px;">
            <h2 style="color: #06b6d4; margin-top: 0;">Your SwimTrackPro Guest Login Details</h2>
            <p>Hi {account['username'] or 'Swimmer'},</p>
            <p>Your email has been verified. Use the details below on the Guest Login Gateway:</p>
            <table style="width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 8px; padding: 14px; margin: 16px 0;">
                <tr><td style="padding: 8px 12px; color: #94a3b8;">Username</td><td style="padding: 8px 12px; font-weight: bold; color: #ffffff;">{account['username'] or '--'}</td></tr>
                <tr><td style="padding: 8px 12px; color: #94a3b8;">Mobile Number</td><td style="padding: 8px 12px; font-weight: bold; color: #ffffff;">{account['phone']}</td></tr>
                {id_row_html}
                <tr><td style="padding: 8px 12px; color: #94a3b8;">Swimmer(s)</td><td style="padding: 8px 12px; color: #e2e8f0;">{swimmers_str}</td></tr>
            </table>
            <p style="font-size: 13px; color: #94a3b8;">Please enter your <strong>Username</strong> and <strong>Mobile Number</strong> exactly as shown above when logging in as Guest.</p>
        </div>
        """

        send_email(
            subject="Your SwimTrackPro Guest Login Details",
            html_content=details_html,
            to_email=target_email,
            to_name=account["username"] or "Guest Swimmer",
        )

        return jsonify({
            "success": True,
            "email_saved_new": not bool(stored_email),
            "login_details": {
                "username": account["username"],
                "phone": account["phone"],
                "id_number": account["id_number"],
                "swimmers": account["swimmers"],
                "email": target_email,
            },
            "message": f"Email verified! Your login details have been sent to {target_email}.",
        })

    app.add_url_rule(
        "/guest-forgot-details",
        endpoint="guest_forgot_details",
        view_func=guest_forgot_details,
        methods=["GET"],
    )
    app.add_url_rule(
        "/api/guest/recovery/lookup",
        endpoint="guest_recovery_lookup",
        view_func=guest_recovery_lookup,
        methods=["POST"],
    )
    app.add_url_rule(
        "/api/guest/recovery/send-otp",
        endpoint="guest_recovery_send_otp",
        view_func=guest_recovery_send_otp,
        methods=["POST"],
    )
    def guest_check_phone_status():
        payload = request.get_json(silent=True) or request.form or request.args
        raw_phone = (payload.get("phone") or "").strip()
        clean_phone = _clean_digits(raw_phone)

        from services.validation_service import validate_contact_number
        is_valid_phone, phone_err = validate_contact_number(clean_phone)
        if not is_valid_phone:
            return jsonify({"success": False, "valid": False, "error": phone_err}), 400

        conn = get_pg_connection()
        cursor = conn.cursor()
        try:
            account = _lookup_guest_account_by_phone(cursor, clean_phone)
        finally:
            conn.close()

        if account["is_blocked"]:
            return jsonify({
                "success": True,
                "valid": True,
                "exists": True,
                "is_blocked": True,
                "status": "blocked",
            })

        return jsonify({
            "success": True,
            "valid": True,
            "exists": bool(account["found"]),
            "is_blocked": False,
            "status": "existing" if account["found"] else "new",
        })

    app.add_url_rule(
        "/api/guest/check-phone-status",
        endpoint="guest_check_phone_status",
        view_func=guest_check_phone_status,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/api/guest/recovery/verify-otp",
        endpoint="guest_recovery_verify_otp",
        view_func=guest_recovery_verify_otp,
        methods=["POST"],
    )

    app.add_url_rule(
        "/login",
        endpoint="login",
        view_func=login,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/forgot-password",
        endpoint="forgot_password",
        view_func=forgot_password,
        methods=["GET", "POST"],
    )
    app.add_url_rule(
        "/verify-otp",
        endpoint="verify_otp",
        view_func=verify_otp,
        methods=["POST"],
    )
    app.add_url_rule(
        "/register",
        endpoint="register_page",
        view_func=register_page,
        methods=["GET"],
    )
    app.add_url_rule(
        "/register_trainer",
        endpoint="register_trainer",
        view_func=register_trainer,
        methods=["POST"],
    )
    app.add_url_rule(
        "/terms-agreement",
        endpoint="terms_agreement_page",
        view_func=terms_agreement_page,
        methods=["GET"],
    )
