"""General routes: profile, ID cards, coach details/feedback, admin management, gallery, pricing, and SEO."""

from datetime import datetime
import json
import os
from flask import Response, flash, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from core.auth import admin_required, login_required, trainer_required
from core.cache import invalidate_cache
from core.db import db_cursor
from core.responses import get_payload
from core.security import clean_phone, hash_password
from repositories import account_repo, booking_repo, notice_repo, trainer_repo, visitor_repo
from services.cloudinary_service import delete_image, upload_image
from services.email_service import send_booking_deleted_alert, send_booking_deleted_email
from services.pricing_service import get_base_prices, get_package_quote, get_pricing_config_dict, update_base_prices
from services.promotion_service import save_promotion, toggle_promotion_status
from services.settings_service import get_setting, set_setting
from services.terms_service import get_terms_metadata, record_user_consent

_ALLOWED_GALLERY_SECTIONS = ("achievements", "coaching", "swimmers")


def _wants_json():
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.is_json
        or request.form.get("is_ajax") == "true"
    )


def about_trainer():
    current_role = session.get("role", "guest")
    assigned_usernames = []
    trainers = []

    with db_cursor() as cur:
        if current_role == "trainer":
            trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip()
            cur.execute(
                """
                SELECT username, name, phone, email, experience, qualification, currently_working,
                       residence_location, rating, photos, whatsapp, bio, specialties,
                       instagram, facebook, twitter, youtube, id_number, profile_pic_url
                FROM trainers WHERE LOWER(username) = LOWER(%s)
                """,
                (trainer_user,),
            )
            trainers = cur.fetchall()
        else:
            phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
            acc = account_repo.find_account_by_phone(phone) if phone else None
            if acc:
                cur.execute(
                    "SELECT DISTINCT LOWER(trainer_username) FROM bookings WHERE account_id = %s AND trainer_username IS NOT NULL",
                    (acc["id"],),
                )
                assigned_usernames = [r[0] for r in cur.fetchall() if r[0]]
            if assigned_usernames:
                cur.execute(
                    """
                    SELECT username, name, phone, email, experience, qualification, currently_working,
                           residence_location, rating, photos, whatsapp, bio, specialties,
                           instagram, facebook, twitter, youtube, id_number, profile_pic_url
                    FROM trainers
                    WHERE LOWER(username) = ANY(%s) AND is_approved = TRUE AND COALESCE(is_blocked, FALSE) = FALSE
                    """,
                    (assigned_usernames,),
                )
                trainers = cur.fetchall()

        coaches_list = []
        for r in trainers:
            username = r[0]
            cur.execute(
                """
                SELECT COALESCE(NULLIF(TRIM(a.owner_name), ''), 'Swimmer'), cf.rating, cf.comment, cf.created_at
                FROM coach_feedback cf
                LEFT JOIN accounts a ON a.id = cf.account_id
                WHERE LOWER(cf.trainer_username) = LOWER(%s)
                ORDER BY cf.created_at DESC
                """,
                (username,),
            )
            fb_rows = cur.fetchall()
            if not fb_rows:
                try:
                    cur.execute(
                        """
                        SELECT COALESCE(NULLIF(TRIM(guest_name), ''), 'Swimmer'), rating, comment, created_at
                        FROM public.coach_feedback
                        WHERE LOWER(trainer_username) = LOWER(%s)
                        ORDER BY created_at DESC
                        """,
                        (username,),
                    )
                    fb_rows = cur.fetchall()
                except Exception:
                    cur.connection.rollback()
                    fb_rows = []
            feedbacks = [
                {
                    "guest_name": (f[0] or "Swimmer").strip().split(" ")[0],
                    "rating": int(f[1] or 5),
                    "comment": f[2] or "",
                    "created_at": f[3].strftime("%Y-%m-%d") if f[3] else "--",
                }
                for f in fb_rows
            ]
            coaches_list.append({
                "username": username,
                "name": r[1],
                "phone": r[2] or "",
                "email": r[3] or "",
                "experience": r[4] or "5+ Years",
                "qualification": r[5] or "Certified Swim Coach",
                "currently_working": r[6] or "Independent Doorstep Coach",
                "residence_location": r[7] or "Hyderabad",
                "rating": float(r[8]) if r[8] is not None else 5.0,
                "photos": [p.strip() for p in (r[9] or "").split(",") if p.strip()],
                "whatsapp": r[10] or r[2] or "",
                "bio": r[11] or "",
                "specialties": r[12] or "",
                "instagram": r[13] or "",
                "facebook": r[14] or "",
                "twitter": r[15] or "",
                "youtube": r[16] or "",
                "id_number": r[17] or "",
                "profile_pic": r[18] or "",
                "feedbacks": feedbacks,
            })

    return render_template(
        "about_trainer.html",
        coaches=coaches_list,
        role=current_role,
        assigned_usernames=assigned_usernames,
        admin_phone=get_setting("trainer_phone", ""),
    )


def help_page():
    return render_template("help.html", role=session.get("role", "guest"))


def about_swimming():
    return render_template("about_swimming.html", role=session.get("role", "guest"))


def about_page():
    return render_template("about.html", role=session.get("role", "guest"))


def faq_page():
    return render_template("faq.html", role=session.get("role", "guest"))


def marketing_materials():
    return render_template("marketing_materials.html", role=session.get("role", "guest"))


@trainer_required("Only coach can update notice.")
def update_notice():
    notice_message = (request.form.get("notice") or "").strip()
    trainer_user = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE trainers SET notice = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)", (notice_message, trainer_user))
    flash("Notice Board updated successfully.", "success")
    return redirect(url_for("index"))


@login_required
def profile_page():
    """Unified Swimmer / Coach / Admin profile view & update."""
    current_role = session.get("role", "guest")
    admin_override_role = request.args.get("user_type", "").strip().lower() if current_role == "admin" else ""
    admin_target_id = request.args.get("id", "").strip() if current_role == "admin" else ""

    # 1. Guest / Swimmer profile
    if current_role == "guest" or (current_role == "admin" and admin_override_role == "swimmer"):
        raw_phone = admin_target_id if (current_role == "admin" and admin_target_id) else (session.get("guest_phone") or session.get("phone") or "")
        swimmer_phone = clean_phone(raw_phone)
        if not swimmer_phone:
            flash("Please log in with a valid mobile number.", "warning")
            return redirect(url_for("index"))

        if request.method == "POST":
            goals_list = request.form.getlist("swimming_goals")
            days_list = request.form.getlist("preferred_days")
            form_data = {
                "name": request.form.get("name", "").strip(),
                "dob": request.form.get("dob", "").strip(),
                "gender": request.form.get("gender", "").strip(),
                "email": request.form.get("email", "").strip(),
                "address": request.form.get("address", "").strip(),
                "city": request.form.get("city", "").strip(),
                "state": request.form.get("state", "").strip(),
                "pincode": request.form.get("pincode", "").strip(),
                "preferred_location": request.form.get("preferred_location", "").strip(),
                "skill_level": request.form.get("skill_level", "").strip(),
                "experience": request.form.get("experience", "").strip(),
                "swimming_goals": ",".join(goals_list) if goals_list else request.form.get("swimming_goals", "").strip(),
                "training_type": request.form.get("training_type", "").strip(),
                "preferred_days": ",".join(days_list) if days_list else request.form.get("preferred_days", "").strip(),
                "preferred_time": request.form.get("preferred_time", "").strip(),
                "swimmer_type": request.form.get("swimmer_type", "").strip(),
                "height": request.form.get("height", "").strip(),
                "emergency_name": request.form.get("emergency_name", "").strip(),
                "emergency_phone": request.form.get("emergency_phone", "").strip(),
                "medical_notes": request.form.get("medical_notes", "").strip(),
                "account_status": request.form.get("account_status", "Active").strip() if current_role == "admin" else None,
            }
            account_id = account_repo.update_guest_profile(swimmer_phone, form_data, is_admin=(current_role == "admin"))
            if account_id and form_data["preferred_location"]:
                account_repo.ensure_client_location(account_id, form_data["preferred_location"], label="Preferred Pool")

            if current_role == "guest":
                if form_data["name"]:
                    session["user_name"] = form_data["name"]
                session["email"] = form_data["email"]
                session["email_verified"] = bool(form_data["email"])

            flash("Swimmer Profile updated successfully!", "success")
            if current_role == "admin":
                return redirect(url_for("profile_page", user_type="swimmer", id=swimmer_phone))
            return redirect(url_for("profile_page"))

        acc = account_repo.find_account_by_phone(swimmer_phone)
        if not acc:
            acc = account_repo.get_or_create_guest_account(swimmer_phone, session.get("user_name") or "Guest Swimmer")

        swimmer_dict = dict(acc)
        swimmer_dict["name"] = acc.get("owner_name") or ""
        reg_date = acc["created_at"].strftime("%b %Y") if acc.get("created_at") else "2026"
        saved_locations = account_repo.get_locations_for_account(acc["id"])

        return render_template(
            "profile.html",
            role="guest",
            profile_type="swimmer",
            swimmer=swimmer_dict,
            swimmer_goals=[g.strip() for g in (swimmer_dict.get("swimming_goals") or "").split(",") if g.strip()],
            swimmer_days=[d.strip() for d in (swimmer_dict.get("preferred_days") or "").split(",") if d.strip()],
            saved_locations=saved_locations,
            id_number=swimmer_dict.get("id_number") or session.get("id_number") or "STPS0001",
            profile_pic=swimmer_dict.get("profile_pic_url") or "",
            member_since=reg_date,
            is_admin_override=(current_role == "admin"),
            admin_target_id=swimmer_phone,
        )

    # 2. Coach / Trainer profile
    if current_role == "trainer" or (current_role == "admin" and admin_override_role == "trainer"):
        trainer_user = admin_target_id if (current_role == "admin" and admin_target_id) else (session.get("trainer_username") or "")
        trainer_repo.ensure_trainer_availability_schema()
        if request.method == "POST":
            with db_cursor(commit=True) as cur:
                new_username = (request.form.get("username") or "").strip().lower()
                if new_username and new_username != trainer_user.lower():
                    cur.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s) AND LOWER(username) <> LOWER(%s)", (new_username, trainer_user))
                    if cur.fetchone():
                        flash(f"Username '@{new_username}' is already in use by another coach.", "danger")
                        return redirect(url_for("profile_page"))
                    cur.execute("UPDATE trainers SET username = %s WHERE LOWER(username) = LOWER(%s)", (new_username, trainer_user))
                    if current_role == "trainer":
                        session["trainer_username"] = new_username
                    trainer_user = new_username

                name = (request.form.get("name") or "").strip()
                if current_role == "trainer":
                    cur.execute("SELECT name FROM trainers WHERE LOWER(username) = LOWER(%s)", (trainer_user,))
                    existing = cur.fetchone()
                    if existing and existing[0]:
                        name = existing[0]

                spec_list = request.form.getlist("specialties")
                levels_list = request.form.getlist("coaching_levels")
                lang_list = request.form.getlist("languages")
                loc_list = request.form.getlist("training_locations")
                days_list = request.form.getlist("preferred_training_days")

                try:
                    max_students = int(request.form.get("max_students") or 5)
                except ValueError:
                    max_students = 5

                existing_locs = trainer_repo.get_trainer_locations(trainer_user)
                if existing_locs:
                    locations_summary = ", ".join(item["location_name"] for item in existing_locs)
                else:
                    locations_summary = ",".join(loc_list) if loc_list else (request.form.get("training_locations") or "").strip()

                cur.execute(
                    """
                    UPDATE trainers SET
                        name = %s, phone = %s, email = %s, whatsapp = %s, dob = %s, gender = %s,
                        professional_title = %s, bio = %s, experience = %s, specialties = %s,
                        coaching_levels = %s, languages = %s, qualification = %s,
                        currently_working = %s, residence_location = %s, certificate_validity = %s,
                        training_locations = %s, preferred_training_days = %s, available_slots = %s,
                        training_type = %s, max_students = %s, public_profile_visible = %s,
                        show_experience = %s, show_qualifications = %s, show_profile_photo = %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE LOWER(username) = LOWER(%s)
                    """,
                    (
                        name,
                        (request.form.get("phone") or "").strip(),
                        (request.form.get("email") or "").strip(),
                        (request.form.get("whatsapp") or "").strip(),
                        (request.form.get("dob") or "").strip(),
                        (request.form.get("gender") or "").strip(),
                        (request.form.get("professional_title") or "").strip(),
                        (request.form.get("bio") or "").strip(),
                        (request.form.get("experience") or "").strip(),
                        ",".join(spec_list) if spec_list else (request.form.get("specialties") or "").strip(),
                        ",".join(levels_list) if levels_list else (request.form.get("coaching_levels") or "").strip(),
                        ",".join(lang_list) if lang_list else (request.form.get("languages") or "").strip(),
                        (request.form.get("qualification") or "").strip(),
                        (request.form.get("currently_working") or "").strip(),
                        (request.form.get("residence_location") or "").strip(),
                        (request.form.get("certificate_validity") or "").strip(),
                        locations_summary,
                        ",".join(days_list) if days_list else (request.form.get("preferred_training_days") or "").strip(),
                        (request.form.get("available_slots") or "[]").strip(),
                        (request.form.get("training_type") or "").strip(),
                        max_students,
                        bool(request.form.get("public_profile_visible")),
                        bool(request.form.get("show_experience")),
                        bool(request.form.get("show_qualifications")),
                        bool(request.form.get("show_profile_photo")),
                        trainer_user,
                    ),
                )
                if current_role == "admin":
                    if "is_blocked" in request.form:
                        cur.execute(
                            "UPDATE trainers SET is_blocked = %s WHERE LOWER(username) = LOWER(%s)",
                            (str(request.form.get("is_blocked")).lower() == "true", trainer_user),
                        )
                    if "profile_approval_status" in request.form:
                        cur.execute(
                            "UPDATE trainers SET profile_approval_status = %s WHERE LOWER(username) = LOWER(%s)",
                            ((request.form.get("profile_approval_status") or "Approved").strip(), trainer_user),
                        )

            has_avail_field = ("availability_form_present" in request.form) or ("is_active" in request.form)
            if has_avail_field:
                requested_is_active = str(request.form.get("is_active") or "").strip().lower() in ("true", "1", "yes", "on")
                avail_ok, avail_msg, _avail_data, _avail_code = trainer_repo.set_trainer_availability(
                    trainer_user, requested_is_active
                )
            else:
                avail_ok, avail_msg = True, ""
            invalidate_cache("coaches:")
            if not avail_ok:
                flash(f"Profile details saved, but availability could not be set Active: {avail_msg}", "danger")
            else:
                flash("Coach Profile updated successfully!", "success")
            if current_role == "admin":
                return redirect(url_for("profile_page", user_type="trainer", id=trainer_user))
            return redirect(url_for("profile_page"))

        trainer_dict = trainer_repo.get_trainer_by_username(trainer_user) or {}
        with db_cursor() as cur:
            cur.execute(
                """
                SELECT id, photo_url, section, caption, is_published, created_at
                FROM gallery_photos
                WHERE LOWER(trainer_username) = LOWER(%s)
                ORDER BY created_at DESC
                """,
                (trainer_user,),
            )
            coach_gallery_photos = [
                {
                    "id": r[0],
                    "url": r[1],
                    "section": r[2],
                    "caption": r[3] or "",
                    "is_published": bool(r[4]),
                    "created_at": r[5].strftime("%Y-%m-%d") if r[5] else "",
                }
                for r in cur.fetchall()
            ]

        return render_template(
            "profile.html",
            role="trainer",
            profile_type="trainer",
            trainer=trainer_dict,
            trainer_locations=trainer_dict.get("locations", []),
            trainer_active_location=trainer_dict.get("active_location", ""),
            trainer_specialties=[s.strip() for s in (trainer_dict.get("specialties") or "").split(",") if s.strip()],
            trainer_levels=[l.strip() for l in (trainer_dict.get("coaching_levels") or "").split(",") if l.strip()],
            trainer_languages=[lang.strip() for lang in (trainer_dict.get("languages") or "").split(",") if lang.strip()],
            trainer_days=[d.strip() for d in (trainer_dict.get("preferred_training_days") or "").split(",") if d.strip()],
            id_number=trainer_dict.get("id_number") or session.get("id_number") or "STPC0001",
            profile_pic=trainer_dict.get("profile_pic_url") or "",
            coach_photos=coach_gallery_photos,
            is_admin_override=(current_role == "admin"),
            admin_target_id=trainer_user,
        )

    # 3. Admin Profile Overview & Directory
    if current_role == "admin":
        trainer_repo.ensure_trainer_availability_schema()
        all_swimmers = account_repo.list_all_accounts_for_admin()
        with db_cursor() as cur:
            cur.execute(
                """
                SELECT username, name, phone, experience, qualification, is_blocked,
                       profile_approval_status, COALESCE(profile_pic_url, ''), id_number,
                       COALESCE(is_active, TRUE)
                FROM trainers ORDER BY name ASC
                """
            )
            all_trainers = [
                {
                    "username": r[0],
                    "name": r[1],
                    "phone": r[2] or "",
                    "experience": r[3] or "5+ yrs",
                    "qualification": r[4] or "Certified Coach",
                    "is_blocked": bool(r[5]),
                    "status": r[6] or "Approved",
                    "photo": r[7],
                    "id_number": r[8] or "",
                    "is_active": bool(r[9]),
                }
                for r in cur.fetchall()
            ]

        return render_template(
            "profile.html",
            role="admin",
            profile_type="admin",
            admin_name=session.get("user_name", "Super Admin"),
            admin_username="admin",
            id_number=session.get("id_number", "STPA0001"),
            profile_pic=get_setting("admin_profile_pic", ""),
            all_swimmers=all_swimmers,
            all_trainers=all_trainers,
        )

    flash("Please log in to view your profile.", "warning")
    return redirect(url_for("index"))


@login_required
def profile_upload_photo():
    if session.get("role") != "trainer":
        flash("Only trainers can upload photos.", "error")
        return redirect(url_for("index"))

    trainer_user = (session.get("trainer_username") or "").strip().lower()
    files = request.files.getlist("training_pics") or request.files.getlist("training_pic")
    if not files or all(not f or not f.filename for f in files):
        if "training_pic" in request.files and request.files["training_pic"].filename:
            files = [request.files["training_pic"]]
        else:
            flash("No file selected.", "error")
            return redirect(url_for("profile_page"))

    section = (request.form.get("section") or "coaching").strip().lower()
    if section not in _ALLOWED_GALLERY_SECTIONS:
        section = "coaching"
    caption = (request.form.get("caption") or "").strip()

    trainer = trainer_repo.get_trainer_by_username(trainer_user)
    coach_name = trainer["name"] if trainer else trainer_user
    current_photos = (trainer or {}).get("photos") or ""
    uploaded_urls = []

    with db_cursor(commit=True) as cur:
        for file in files:
            if file and file.filename:
                cloud_url = upload_image(file, folder=f"swimtrackpro/coaches/{trainer_user}_gallery")
                if cloud_url:
                    uploaded_urls.append(cloud_url)
                    cur.execute(
                        """
                        INSERT INTO gallery_photos (photo_url, trainer_username, display_label, section, caption, is_published, uploaded_by)
                        VALUES (%s, %s, %s, %s, %s, FALSE, 'coach')
                        """,
                        (cloud_url, trainer["username"] if trainer else trainer_user, coach_name, section, caption or f"Training session with Coach {coach_name}"),
                    )
        if uploaded_urls:
            merged = [p.strip() for p in current_photos.split(",") if p.strip()] + uploaded_urls
            cur.execute("UPDATE trainers SET photos = %s WHERE LOWER(username) = LOWER(%s)", (",".join(merged), trainer_user))

    invalidate_cache("coaches:")
    invalidate_cache("gallery:")
    if uploaded_urls:
        flash(f"{len(uploaded_urls)} photo(s) submitted to album! Admin will review and publish them.", "success")
    else:
        flash("Failed to upload photo(s). Please try again.", "error")

    if _wants_json():
        return jsonify({"success": True, "count": len(uploaded_urls)})
    return redirect(url_for("profile_page"))


def logout():
    session.clear()
    return redirect(url_for("index"))


@admin_required("Only super admin can approve trainers.")
def approve_trainer(username):
    trainer_repo.ensure_trainer_availability_schema()
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE trainers SET is_approved = TRUE, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)", (username,))
        trainer_repo.ensure_trainer_locations_seeded(username, cur=cur)
    invalidate_cache("coaches:")
    flash(f"Trainer '{username}' approved successfully.", "success")
    return redirect(url_for("index") + "?section=coaches")


@admin_required("Only super admin can reject trainers.")
def reject_trainer(username):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
    invalidate_cache("coaches:")
    flash(f"Trainer '{username}' rejected and registration deleted.", "success")
    return redirect(url_for("index") + "?section=coaches")


@admin_required("Only super admin can verify trainer proofs.")
def verify_trainer_proof(username):
    payload = get_payload()
    proof_type = (payload.get("proof_type") or "").strip().lower()
    raw_status = (payload.get("status") or "").strip().lower()
    if raw_status in ("accepted", "verified", "accept"):
        status_val = "Verified"
    elif raw_status in ("decline", "declined", "reject", "rejected"):
        status_val = "Declined"
    else:
        status_val = "Pending"

    if proof_type not in ("id_proof", "qualification"):
        if _wants_json():
            return jsonify({"success": False, "error": "Invalid proof type."}), 400
        flash("Invalid proof type.", "danger")
        return redirect(url_for("index") + "?section=coaches")

    col = "id_proof_status" if proof_type == "id_proof" else "qualification_status"
    with db_cursor(commit=True) as cur:
        cur.execute(f"UPDATE trainers SET {col} = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)", (status_val, username.strip()))

    proof_label = "ID Proof" if proof_type == "id_proof" else "Qualification Certificate"
    msg = f"{proof_label} for coach '{username}' marked as {status_val}."
    if _wants_json():
        return jsonify({"success": True, "username": username, "proof_type": proof_type, "status": status_val, "message": msg})
    flash(msg, "success")
    return redirect(url_for("index") + "?section=coaches")


@admin_required("Only super admin can verify trainer proofs.")
def verify_trainer_proof_alt():
    username = (get_payload().get("username") or "").strip()
    return verify_trainer_proof(username)


@admin_required("Only super admin can delete bookings.")
def admin_delete_booking(booking_id):
    booking = booking_repo.get_booking_by_id(booking_id)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (str(booking_id),))

    if booking:
        try:
            send_booking_deleted_email(booking)
            send_booking_deleted_alert(booking)
        except Exception as exc:
            print("Admin delete booking email warning:", exc)

    flash(f"Booking ID {booking_id} deleted successfully.", "success")
    return redirect(url_for("index"))


@admin_required("Only admin can assign coaches.")
def assign_coach(booking_id):
    trainer_username = trainer_repo.resolve_canonical_username(request.form.get("trainer_username"))
    if not trainer_username:
        flash("Coach not found.", "danger")
        return redirect(request.referrer or url_for("index"))
    with db_cursor(commit=True) as cur:
        cur.execute("UPDATE bookings SET trainer_username = %s WHERE id = %s", (trainer_username, str(booking_id)))
    flash("Coach assigned successfully.", "success")
    return redirect(request.referrer or url_for("index"))


@login_required
def submit_coach_feedback(trainer_username):
    wants_json = _wants_json()
    if session.get("role", "guest") != "guest":
        if wants_json:
            return jsonify({"success": False, "message": "Only guests/swimmers can leave feedback."}), 403
        flash("Only guests/swimmers can leave feedback.", "error")
        return redirect(request.referrer or url_for("index"))

    payload = get_payload() if request.is_json else {}
    raw_rating = payload.get("rating") if request.is_json else request.form.get("rating")
    raw_comment = payload.get("comment") if request.is_json else request.form.get("comment")
    booking_id = str((payload.get("booking_id") if request.is_json else request.form.get("booking_id")) or "").strip()

    try:
        rating_val = int(raw_rating or 0)
        if not (1 <= rating_val <= 5):
            raise ValueError()
    except (ValueError, TypeError):
        if wants_json:
            return jsonify({"success": False, "message": "Rating must be between 1 and 5."}), 400
        flash("Rating must be an integer between 1 and 5.", "warning")
        return redirect(request.referrer or url_for("index"))

    comment = (raw_comment or "").strip()
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        if wants_json:
            return jsonify({"success": False, "message": "Account not found."}), 404
        flash("Account not found.", "error")
        return redirect(request.referrer or url_for("index"))

    t_target = trainer_username.strip().lower()
    bookings = booking_repo.list_bookings_for_guest(account_id=acc["id"])
    eligible = any(
        (b.get("trainer_username") or "").strip().lower() == t_target
        and (b.get("completed_classes", 0) > 0 or b.get("is_completed", False))
        for b in bookings
    )
    if not eligible:
        msg = "You can only submit a review for an active or completed session with this coach."
        if wants_json:
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "error")
        return redirect(request.referrer or url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute("SELECT username FROM trainers WHERE LOWER(username) = LOWER(%s) AND is_approved = TRUE", (t_target,))
        t_row = cur.fetchone()
        if not t_row:
            if wants_json:
                return jsonify({"success": False, "message": "Coach not found or not approved."}), 404
            flash("Coach not found or not approved.", "error")
            return redirect(request.referrer or url_for("index"))
        actual_trainer = t_row[0]

        cur.execute(
            """
            INSERT INTO coach_feedback (trainer_username, account_id, rating, comment)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (trainer_username, account_id) DO UPDATE SET
                rating = EXCLUDED.rating,
                comment = EXCLUDED.comment,
                created_at = CURRENT_TIMESTAMP
            """,
            (actual_trainer, acc["id"], rating_val, comment),
        )
        cur.execute("SELECT AVG(rating) FROM coach_feedback WHERE LOWER(trainer_username) = LOWER(%s)", (actual_trainer,))
        avg_row = cur.fetchone()
        if avg_row and avg_row[0] is not None:
            cur.execute("UPDATE trainers SET rating = %s WHERE username = %s", (round(float(avg_row[0]), 2), actual_trainer))

        cur.execute(
            """
            UPDATE bookings
            SET feedback_prompt_count = 2,
                feedback_prompt_last_at = CURRENT_TIMESTAMP
            WHERE account_id = %s
              AND LOWER(trainer_username) = LOWER(%s)
              AND (id = %s OR booking_code = %s OR %s = '')
            """,
            (acc["id"], actual_trainer, booking_id, booking_id, booking_id),
        )

    session["feedback_prompted_this_session"] = booking_id or actual_trainer
    invalidate_cache("reviews:")
    invalidate_cache("coaches:")
    if wants_json:
        return jsonify({"success": True, "message": "Thank you! Your feedback has been submitted."})
    flash("Feedback submitted successfully!", "success")
    return redirect(request.referrer or url_for("index"))


@login_required
def dismiss_feedback_prompt():
    if session.get("role", "guest") != "guest":
        return jsonify({"success": False, "message": "Only guests/swimmers can dismiss feedback prompts."}), 403

    payload = get_payload()
    booking_id = str(payload.get("booking_id") or "").strip()
    if not booking_id:
        return jsonify({"success": False, "message": "booking_id is required."}), 400

    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        return jsonify({"success": False, "message": "Account not found."}), 404

    booking = booking_repo.get_booking_by_id(booking_id)
    if not booking or str(booking.get("account_id")) != str(acc["id"]):
        return jsonify({"success": False, "message": "Booking not found."}), 404

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET feedback_prompt_count = LEAST(COALESCE(feedback_prompt_count, 0) + 1, 2),
                feedback_prompt_last_at = CURRENT_TIMESTAMP
            WHERE id = %s AND account_id = %s
            RETURNING feedback_prompt_count
            """,
            (str(booking["id"]), acc["id"]),
        )
        row = cur.fetchone()

    session["feedback_prompted_this_session"] = str(booking["id"])
    return jsonify({
        "success": True,
        "feedback_prompt_count": int(row[0]) if row else 1,
    })


def track_visitor_event():
    """Record anonymous & guest swimmer visitor page views, foreground time, and CTAs."""
    role = (session.get("role") or "").strip().lower()
    ua = request.headers.get("User-Agent", "")
    if role in ("admin", "trainer") or visitor_repo.is_bot_user_agent(ua):
        return jsonify({"success": True, "tracked": False})

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raw_body = request.get_data(as_text=True) or ""
        try:
            data = json.loads(raw_body) if raw_body.strip() else {}
        except Exception:
            data = {}

    event_type = str(data.get("event_type") or "page_view").strip()
    if event_type not in ("page_view", "page_leave", "cta_booking"):
        return jsonify({"success": False, "message": "Invalid event_type."}), 400

    raw_vid = request.cookies.get("stp_vid") or data.get("visitor_id") or ""
    vid = visitor_repo.resolve_visitor_id(raw_vid, request.remote_addr or "", ua)
    clean_path = visitor_repo.sanitize_path(data.get("path") or "/")
    ref_dom = visitor_repo.extract_referrer_domain(
        data.get("referrer") or request.referrer or "",
        data.get("utm_source") or "",
        request.host or "",
    )
    utm_src = str(data.get("utm_source") or "").strip().lower()[:80]
    dev_type = visitor_repo.detect_device_type(ua)
    is_auth = bool(session.get("user_name")) and role == "guest"
    acc_id = session.get("account_id") if is_auth else None
    user_label = (session.get("user_name") or "") if is_auth else ""
    try:
        dur_sec = max(0, min(int(float(data.get("duration_sec") or 0)), 7200))
    except (TypeError, ValueError):
        dur_sec = 0

    tracked = visitor_repo.record_event(
        visitor_id=vid,
        event_type=event_type,
        path=clean_path,
        visit_session_id=str(data.get("visit_session_id") or ""),
        referrer_domain=ref_dom,
        utm_source=utm_src,
        device_type=dev_type,
        duration_sec=dur_sec,
        is_authenticated=is_auth,
        account_id=acc_id,
        user_label=user_label,
        role=role,
        user_agent=ua,
    )
    resp = jsonify({"success": True, "tracked": bool(tracked)})
    if not request.cookies.get("stp_vid") and tracked:
        resp.set_cookie("stp_vid", vid, max_age=365 * 86400, samesite="Lax", httponly=False)
    return resp


@login_required
def accept_updated_terms():
    role = str(session.get("role") or "guest").strip().lower()
    if role not in ("guest", "trainer"):
        return jsonify({"success": False, "message": "Admin does not require terms acceptance."}), 400

    payload = get_payload()
    accepted = str(payload.get("accepted") or request.form.get("accepted") or "").strip().lower() in ("true", "1", "yes", "on")
    if not accepted:
        return jsonify({"success": False, "message": "Please check the box to accept the Terms & Conditions."}), 400

    meta = get_terms_metadata()
    ip_addr = request.headers.get("X-Forwarded-For", request.remote_addr or "")
    ok = record_user_consent(
        role,
        version=meta["version"],
        ip_addr=ip_addr,
        account_id=session.get("account_id"),
        phone=session.get("guest_phone") or session.get("phone"),
        trainer_username=session.get("trainer_username") or session.get("user_name"),
    )
    if not ok:
        return jsonify({"success": False, "message": "Could not update Terms consent record."}), 404

    session["consent_version"] = meta["version"]
    return jsonify({
        "success": True,
        "consent_version": meta["version"],
        "updated_at": meta["updated_at"],
    })


@admin_required("Only admin can block trainers.")
def toggle_block_trainer(username):
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT is_blocked FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
        row = cur.fetchone()
        if row:
            new_status = not bool(row[0])
            cur.execute("UPDATE trainers SET is_blocked = %s WHERE LOWER(username) = LOWER(%s)", (new_status, username))
            invalidate_cache("coaches:")
            flash(
                f"Trainer {username} has been {'blocked and suspended' if new_status else 'unblocked'}.",
                "danger" if new_status else "success",
            )
    return redirect(url_for("index") + "?section=coaches")


@admin_required("Only admin can block students.")
def toggle_block_student(phone):
    clean_p = clean_phone(phone)
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT id, is_blocked FROM accounts WHERE phone = %s", (clean_p,))
        row = cur.fetchone()
        if row:
            new_status = not bool(row[1])
            cur.execute("UPDATE accounts SET is_blocked = %s WHERE id = %s", (new_status, row[0]))
            cur.execute("UPDATE students SET is_blocked = %s WHERE account_id = %s", (new_status, row[0]))
            flash(
                f"Student with phone {clean_p} has been {'blocked and suspended' if new_status else 'unblocked'}.",
                "danger" if new_status else "success",
            )
        else:
            acc = account_repo.get_or_create_guest_account(clean_p, "Blocked Guest")
            cur.execute("UPDATE accounts SET is_blocked = TRUE WHERE id = %s", (acc["id"],))
            flash(f"Phone {clean_p} has been added to blocked list.", "danger")
    return redirect(url_for("index") + "?section=students")


@admin_required("Only admin can delete students.")
def delete_student(phone):
    clean_p = clean_phone(phone)
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM accounts WHERE phone = %s", (clean_p,))
        if cur.rowcount:
            flash(f"Student with phone {clean_p} has been permanently deleted.", "success")
        else:
            flash("Student not found.", "danger")
    return redirect(url_for("index") + "?section=students")


@admin_required("Only admin can edit students.")
def edit_student(phone):
    clean_old = clean_phone(phone)
    new_name = (request.form.get("name") or "").strip()
    new_owner = (request.form.get("owner_name") or "").strip()
    new_phone = clean_phone(request.form.get("owner_phone") or clean_old)
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE accounts SET owner_name = COALESCE(NULLIF(%s, ''), owner_name), phone = %s WHERE phone = %s RETURNING id",
            (new_owner, new_phone, clean_old),
        )
        row = cur.fetchone()
        if row and new_name:
            cur.execute("UPDATE students SET student_name = %s WHERE account_id = %s", (new_name, row[0]))
    flash("Student details updated successfully.", "success")
    return redirect(url_for("index"))


@admin_required("Only admin can update packages.")
def update_package():
    package_key = (request.form.get("package_id") or request.form.get("package_key") or "").strip()
    base_price = request.form.get("base_price")
    discount_percentage = request.form.get("discount_percentage") or 0
    if package_key and base_price is not None:
        with db_cursor(commit=True) as cur:
            cur.execute(
                "UPDATE pricing_plans SET base_price = %s, discount_percentage = %s, updated_at = CURRENT_TIMESTAMP WHERE package_key = %s",
                (int(float(base_price)), int(float(discount_percentage)), package_key),
            )
        invalidate_cache("pricing:")
        flash("Package pricing updated successfully.", "success")
    else:
        flash("Missing pricing fields.", "danger")
    return redirect(url_for("index"))


@admin_required("Only admin can update promotions.")
def update_promotion():
    payload = get_payload()
    message = (payload.get("message") or "").strip()
    if not message:
        if _wants_json():
            return jsonify({"success": False, "message": "Banner announcement message cannot be empty."}), 400
        flash("Banner announcement message cannot be empty.", "warning")
        return redirect(url_for("index"))

    saved_promo = save_promotion(
        event_name=(payload.get("event_name") or "Special Offer").strip(),
        badge_text=(payload.get("badge_text") or "SPECIAL OFFER").strip(),
        message=message,
        cta_text=(payload.get("cta_text") or "Explore Plans").strip(),
        cta_url=(payload.get("cta_url") or "/#plans").strip(),
        banner_theme=(payload.get("banner_theme") or "ocean").strip(),
        is_active=payload.get("is_active") in ("on", "true", "1", True),
    )
    msg = f"Promotional banner for '{saved_promo['event_name']}' updated successfully!"
    if _wants_json():
        return jsonify({"success": True, "message": msg, "promotion": saved_promo})
    flash(msg, "success")
    return redirect(url_for("index"))


@admin_required("Only admin can toggle promotions.")
def toggle_promotion():
    payload = get_payload()
    is_active_val = payload["is_active"] in ("on", "true", "1", True) if "is_active" in payload else None
    updated = toggle_promotion_status(is_active_val)
    status_text = "activated (LIVE on site)" if updated.get("is_active") else "paused / hidden"
    msg = f"Promotional banner is now {status_text}."
    if _wants_json():
        return jsonify({"success": True, "message": msg, "is_active": updated.get("is_active"), "promotion": updated})
    flash(msg, "success")
    return redirect(url_for("index"))


def get_pricing_quote_api():
    payload = get_payload()
    quote = get_package_quote(
        package_key=payload.get("package", "monthly_3d"),
        swimmer_count=payload.get("persons") or payload.get("swimmer_count") or 1,
        session_count=payload.get("session_count"),
        weekly_days=payload.get("weekly_days"),
    )
    return jsonify({"success": True, "quote": quote})


def get_pricing_config_api():
    return jsonify({"success": True, "config": get_pricing_config_dict()})


@admin_required("Only admin can update pricing configuration.")
def admin_update_pricing():
    payload = get_payload()
    base_prices = {}
    for key in ("demo", "single", "monthly_2d", "monthly_3d", "3_months", "custom"):
        if key in payload and str(payload.get(key)).strip() != "":
            try:
                base_prices[key] = int(float(payload.get(key)))
            except (ValueError, TypeError):
                pass
    if base_prices:
        update_base_prices(base_prices)
        current_prices = get_base_prices()
        msg = "Base pricing rates updated successfully."
        if _wants_json():
            return jsonify({"success": True, "message": msg, "base_prices": current_prices})
        flash(msg, "success")
    else:
        flash("No valid base price values provided.", "danger")
    return redirect(url_for("index"))


@admin_required("Only admin can edit trainers.")
def edit_trainer(username):
    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE trainers SET
                name = %s, phone = %s, email = %s, experience = %s,
                qualification = %s, currently_working = %s, residence_location = %s, rating = %s,
                bio = %s, specialties = %s, instagram = %s, facebook = %s, twitter = %s, youtube = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE LOWER(username) = LOWER(%s)
            """,
            (
                request.form.get("name"),
                request.form.get("phone"),
                request.form.get("email"),
                request.form.get("experience"),
                request.form.get("qualification"),
                request.form.get("currently_working"),
                request.form.get("residence_location"),
                request.form.get("rating") or 5.0,
                request.form.get("bio", ""),
                request.form.get("specialties", ""),
                request.form.get("instagram", ""),
                request.form.get("facebook", ""),
                request.form.get("twitter", ""),
                request.form.get("youtube", ""),
                username,
            ),
        )
    if "is_active" in request.form:
        desired_active = str(request.form.get("is_active") or "").strip().lower() in ("true", "1", "yes", "on", "active")
        ok, msg, _data, _code = trainer_repo.set_trainer_availability(username, desired_active)
        if not ok:
            flash(f"Trainer details updated, but availability could not be activated: {msg}", "warning")
            invalidate_cache("coaches:")
            return redirect(url_for("index") + "?section=coaches")
    invalidate_cache("coaches:")
    flash("Trainer details updated successfully.", "success")
    return redirect(url_for("index") + "?section=coaches")


def _resolve_coach_scope_target():
    role = session.get("role")
    payload = get_payload()
    if role == "trainer":
        uname = (session.get("trainer_username") or session.get("user_name") or "").strip()
        return uname, None
    if role == "admin":
        uname = (payload.get("trainer_username") or request.args.get("trainer_username") or "").strip()
        if not uname:
            return None, (jsonify({"success": False, "error": "trainer_username is required."}), 400)
        return uname, None
    return None, (jsonify({"success": False, "error": "Coach or Admin authorization required."}), 403)


@login_required
def api_trainer_availability():
    """Allow a Coach (or Admin) to update availability Active/Inactive, enforcing >=1 active location."""
    target_user, err_resp = _resolve_coach_scope_target()
    if err_resp:
        return err_resp

    trainer = trainer_repo.get_trainer_by_username(target_user)
    if not trainer:
        return jsonify({"success": False, "error": "Coach account not found."}), 404
    if session.get("role") == "trainer" and not trainer.get("is_approved"):
        return jsonify({"success": False, "error": "Coach account must be verified/approved by Admin first."}), 403

    payload = get_payload()
    raw_val = payload.get("is_active")
    if raw_val is None:
        desired = not bool(trainer.get("is_active", True))
    elif isinstance(raw_val, bool):
        desired = raw_val
    else:
        desired = str(raw_val).strip().lower() in ("true", "1", "yes", "on", "active")

    ok, msg, data, code = trainer_repo.set_trainer_availability(trainer["username"], desired)
    if not ok:
        return jsonify({"success": False, "error": msg}), code
    return jsonify({"success": True, "message": msg, **data}), 200


@admin_required("Only super admin can control coach availability.")
def admin_toggle_trainer_availability(username):
    """Toggle a coach's availability Active/Inactive from Admin Console."""
    trainer = trainer_repo.get_trainer_by_username(username)
    if not trainer:
        if _wants_json():
            return jsonify({"success": False, "error": "Coach account not found."}), 404
        flash("Coach account not found.", "danger")
        return redirect(url_for("index") + "?section=coaches")

    payload = get_payload()
    raw_val = payload.get("is_active")
    if raw_val is None:
        desired = not bool(trainer.get("is_active", True))
    elif isinstance(raw_val, bool):
        desired = raw_val
    else:
        desired = str(raw_val).strip().lower() in ("true", "1", "yes", "on", "active")

    ok, msg, data, code = trainer_repo.set_trainer_availability(trainer["username"], desired)
    if _wants_json():
        if not ok:
            return jsonify({"success": False, "error": msg}), code
        return jsonify({"success": True, "message": msg, "username": trainer["username"], **data}), 200

    flash(msg, "success" if ok else "danger")
    return redirect(url_for("index") + "?section=coaches")


@login_required
def api_trainer_locations():
    """List or add coaching locations for a verified coach (or via Admin)."""
    target_user, err_resp = _resolve_coach_scope_target()
    if err_resp:
        return err_resp

    trainer = trainer_repo.get_trainer_by_username(target_user)
    if not trainer:
        return jsonify({"success": False, "error": "Coach account not found."}), 404
    if session.get("role") == "trainer" and not trainer.get("is_approved"):
        return jsonify({"success": False, "error": "Coach account must be verified/approved by Admin before managing locations."}), 403

    if request.method == "GET":
        locs = trainer_repo.get_trainer_locations(trainer["username"])
        return jsonify({
            "success": True,
            "is_active": bool(trainer.get("is_active", True)),
            "active_location": next((l["location_name"] for l in locs if l["is_active"]), ""),
            "locations": locs,
        }), 200

    payload = get_payload()
    loc_name = payload.get("location_name") or payload.get("location") or ""
    ok, msg, data, code = trainer_repo.add_trainer_location(trainer["username"], loc_name)
    if not ok:
        return jsonify({"success": False, "error": msg}), code
    return jsonify({"success": True, "message": msg, **data}), 200


@login_required
def api_trainer_location_toggle(loc_id):
    """Toggle a coaching location Active/Inactive (exclusive single-active switch)."""
    target_user, err_resp = _resolve_coach_scope_target()
    if err_resp:
        return err_resp

    trainer = trainer_repo.get_trainer_by_username(target_user)
    if not trainer:
        return jsonify({"success": False, "error": "Coach account not found."}), 404
    if session.get("role") == "trainer" and not trainer.get("is_approved"):
        return jsonify({"success": False, "error": "Coach account must be verified/approved by Admin first."}), 403

    payload = get_payload()
    raw_val = payload.get("is_active")
    target_active = None
    if raw_val is not None:
        target_active = raw_val if isinstance(raw_val, bool) else str(raw_val).strip().lower() in ("true", "1", "yes", "on")

    ok, msg, data, code = trainer_repo.toggle_trainer_location(trainer["username"], loc_id, target_active=target_active)
    if not ok:
        return jsonify({"success": False, "error": msg}), code
    return jsonify({"success": True, "message": msg, **data}), 200


@login_required
def api_trainer_location_delete(loc_id):
    """Delete an inactive coaching location."""
    target_user, err_resp = _resolve_coach_scope_target()
    if err_resp:
        return err_resp

    trainer = trainer_repo.get_trainer_by_username(target_user)
    if not trainer:
        return jsonify({"success": False, "error": "Coach account not found."}), 404
    if session.get("role") == "trainer" and not trainer.get("is_approved"):
        return jsonify({"success": False, "error": "Coach account must be verified/approved by Admin first."}), 403

    ok, msg, data, code = trainer_repo.delete_trainer_location(trainer["username"], loc_id)
    if not ok:
        return jsonify({"success": False, "error": msg}), code
    return jsonify({"success": True, "message": msg, **data}), 200


@admin_required("Only admin can delete trainer images.")
def delete_trainer_image(username):
    filename = (request.form.get("filename") or "").strip()
    if not filename:
        flash("Filename not provided.", "error")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute("SELECT photos FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
        row = cur.fetchone()
        if row and row[0]:
            photos = [p.strip() for p in row[0].split(",") if p.strip()]
            if filename in photos:
                photos.remove(filename)
                cur.execute("UPDATE trainers SET photos = %s WHERE LOWER(username) = LOWER(%s)", (",".join(photos), username))
                if filename.startswith("http"):
                    delete_image(filename)
                flash("Image deleted successfully.", "success")
            else:
                flash("Image not found in trainer's album.", "warning")

    invalidate_cache("coaches:")
    return redirect(url_for("index") + "?section=coaches")


@trainer_required("Only trainers can update their profile")
def update_trainer_profile():
    username = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE trainers SET
                name = %s, phone = %s, email = %s, experience = %s,
                qualification = %s, currently_working = %s, residence_location = %s, whatsapp = %s,
                bio = %s, specialties = %s, instagram = %s, facebook = %s, twitter = %s, youtube = %s,
                updated_at = CURRENT_TIMESTAMP
            WHERE LOWER(username) = LOWER(%s)
            """,
            (
                request.form.get("name", "").strip(),
                request.form.get("phone", "").strip(),
                request.form.get("email", "").strip(),
                request.form.get("experience", "").strip(),
                request.form.get("qualification", "").strip(),
                request.form.get("currently_working", "").strip(),
                request.form.get("residence_location", "").strip(),
                request.form.get("whatsapp", "").strip(),
                request.form.get("bio", "").strip(),
                request.form.get("specialties", "").strip(),
                request.form.get("instagram", "").strip(),
                request.form.get("facebook", "").strip(),
                request.form.get("twitter", "").strip(),
                request.form.get("youtube", "").strip(),
                username,
            ),
        )
    invalidate_cache("coaches:")
    flash("Profile updated successfully!", "success")
    return redirect(url_for("about_trainer"))


@login_required
def save_trainer_slots():
    if session.get("role") != "trainer":
        return jsonify({"success": False, "error": "Unauthorized"}), 403
    trainer_user = (session.get("trainer_username") or "").strip().lower()
    slots = (request.get_json(silent=True) or {}).get("slots", [])
    trainer_repo.update_trainer_slots(trainer_user, json.dumps(slots))
    return jsonify({"success": True})


@admin_required("Only admin can manage carousel.")
def upload_carousel_image():
    file = request.files.get("carousel_img")
    if not file or not file.filename:
        flash("No file selected.", "error")
        return redirect(url_for("index"))

    cloud_url = upload_image(file, folder="swimtrackpro/admin_carousel")
    if not cloud_url:
        flash("Failed to upload image to Cloudinary.", "error")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute("INSERT INTO homepage_carousel (image_url) VALUES (%s)", (cloud_url,))
    invalidate_cache("homepage_carousel")
    flash("Carousel image uploaded successfully!", "success")
    return redirect(url_for("index") + "?section=promotions")


@admin_required("Only admin can manage carousel.")
def delete_carousel_image(img_id):
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT image_url FROM homepage_carousel WHERE id = %s", (img_id,))
        row = cur.fetchone()
        if row and row[0]:
            delete_image(row[0])
            cur.execute("DELETE FROM homepage_carousel WHERE id = %s", (img_id,))
            flash("Carousel image deleted successfully.", "success")
        else:
            flash("Image not found.", "warning")
    invalidate_cache("homepage_carousel")
    return redirect(url_for("index") + "?section=promotions")


@admin_required("Only admin can manage gallery photos.")
def admin_gallery_upload():
    files = request.files.getlist("photos") or request.files.getlist("photo")
    if not files or all(not f or not f.filename for f in files):
        if "photo" in request.files and request.files["photo"].filename:
            files = [request.files["photo"]]
        else:
            flash("Please select at least one photo to upload.", "error")
            return redirect(url_for("index") + "?section=gallery")

    section = (request.form.get("section") or "swimmers").strip().lower()
    if section not in _ALLOWED_GALLERY_SECTIONS:
        section = "swimmers"
    caption = (request.form.get("caption") or "").strip()

    uploaded_count = 0
    with db_cursor(commit=True) as cur:
        for file in files:
            if file and file.filename:
                cloud_url = upload_image(file, folder=f"swimtrackpro/admin_gallery/{section}")
                if cloud_url:
                    cur.execute(
                        """
                        INSERT INTO gallery_photos (photo_url, display_label, section, caption, is_published, uploaded_by)
                        VALUES (%s, 'SwimTrackPro Academy', %s, %s, TRUE, 'admin')
                        """,
                        (cloud_url, section, caption or "Doorstep Swimming Training in Hyderabad"),
                    )
                    uploaded_count += 1

    invalidate_cache("gallery:")
    flash(f"{uploaded_count} photo(s) uploaded!" if uploaded_count else "Failed to upload photos.", "success" if uploaded_count else "error")
    if _wants_json():
        return jsonify({"success": True, "count": uploaded_count})
    return redirect(url_for("index") + "?section=gallery")


@admin_required("Only admin can edit trainers.")
def admin_gallery_toggle_publish(photo_id):
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT is_published FROM gallery_photos WHERE id = %s", (photo_id,))
        row = cur.fetchone()
        if not row:
            if _wants_json():
                return jsonify({"success": False, "error": "Photo not found"}), 404
            flash("Photo not found.", "warning")
            return redirect(url_for("index") + "?section=gallery")
        new_status = not bool(row[0])
        cur.execute("UPDATE gallery_photos SET is_published = %s WHERE id = %s", (new_status, photo_id))

    invalidate_cache("gallery:")
    flash(f"Photo successfully {'published' if new_status else 'unpublished'}.", "success")
    if _wants_json():
        return jsonify({"success": True, "is_published": new_status})
    return redirect(url_for("index") + "?section=gallery")


@admin_required("Only admin can manage gallery photos.")
def admin_gallery_delete(photo_id):
    with db_cursor(commit=True) as cur:
        cur.execute("SELECT photo_url FROM gallery_photos WHERE id = %s", (photo_id,))
        row = cur.fetchone()
        if row and row[0]:
            if row[0].startswith("http"):
                delete_image(row[0])
            cur.execute("DELETE FROM gallery_photos WHERE id = %s", (photo_id,))
            flash("Gallery photo deleted successfully.", "success")
        else:
            flash("Photo not found.", "warning")
    invalidate_cache("gallery:")
    if _wants_json():
        return jsonify({"success": True})
    return redirect(url_for("index") + "?section=gallery")


@admin_required("Only admin can manage gallery photos.")
def admin_gallery_bulk_action():
    payload = get_payload()
    action = (payload.get("action") or "").strip()
    photo_ids_raw = payload.get("photo_ids", "")
    if isinstance(photo_ids_raw, str):
        photo_ids = [int(x.strip()) for x in photo_ids_raw.split(",") if x.strip().isdigit()]
    elif isinstance(photo_ids_raw, list):
        photo_ids = [int(x) for x in photo_ids_raw if str(x).isdigit()]
    else:
        photo_ids = []

    if not photo_ids:
        if _wants_json():
            return jsonify({"success": False, "error": "No photos selected."}), 400
        flash("Please select at least one photo.", "warning")
        return redirect(url_for("index") + "?section=gallery")

    with db_cursor(commit=True) as cur:
        if action == "publish":
            cur.execute("UPDATE gallery_photos SET is_published = TRUE WHERE id = ANY(%s)", (photo_ids,))
            msg = f"Published {len(photo_ids)} photo(s) to landing page gallery."
        elif action == "unpublish":
            cur.execute("UPDATE gallery_photos SET is_published = FALSE WHERE id = ANY(%s)", (photo_ids,))
            msg = f"Unpublished {len(photo_ids)} photo(s) from landing page gallery."
        elif action == "delete":
            cur.execute("SELECT photo_url FROM gallery_photos WHERE id = ANY(%s)", (photo_ids,))
            for (url,) in cur.fetchall():
                if url and url.startswith("http"):
                    delete_image(url)
            cur.execute("DELETE FROM gallery_photos WHERE id = ANY(%s)", (photo_ids,))
            msg = f"Deleted {len(photo_ids)} photo(s) permanently."
        elif action == "change_section":
            target_sec = (payload.get("target_section") or "coaching").strip().lower()
            if target_sec in _ALLOWED_GALLERY_SECTIONS:
                cur.execute("UPDATE gallery_photos SET section = %s WHERE id = ANY(%s)", (target_sec, photo_ids))
                msg = f"Moved {len(photo_ids)} photo(s) to {target_sec} section."
            else:
                msg = "Invalid target section."
        else:
            msg = "Unknown action."

    invalidate_cache("gallery:")
    flash(msg, "success")
    if _wants_json():
        return jsonify({"success": True, "message": msg, "count": len(photo_ids)})
    return redirect(url_for("index") + "?section=gallery")


@login_required
def delete_account():
    """Anonymize/delete guest PII while preserving financial audit history cleanly."""
    if session.get("role", "guest") != "guest":
        if _wants_json():
            return jsonify({"success": False, "message": "Only swimmer/guest accounts can be deleted via this option."}), 403
        flash("Only swimmer accounts can be self-deleted.", "danger")
        return redirect(url_for("index"))

    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        if _wants_json():
            return jsonify({"success": False, "message": "Account not found."}), 404
        return redirect(url_for("index"))

    bookings = booking_repo.list_bookings_for_guest(account_id=acc["id"])
    active = [
        f"{b.get('package', 'Package')} ({b.get('remaining_classes', 0)} sessions remaining)"
        for b in bookings
        if not b.get("is_completed")
        and (b.get("remaining_classes") or 0) > 0
        and b.get("payment_status") in ("paid", "pending_verification", "pay_later")
    ]
    if active:
        msg = "Cannot delete account: You have ongoing swimming classes with remaining sessions: " + ", ".join(active)
        if _wants_json():
            return jsonify({"success": False, "message": msg}), 400
        flash(msg, "danger")
        return redirect(url_for("index"))

    if acc.get("profile_pic_url") and acc["profile_pic_url"].startswith("http"):
        delete_image(acc["profile_pic_url"])

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE account_id = %s AND payment_status = 'unconfirmed'", (acc["id"],))
        cur.execute("DELETE FROM guest_favorites WHERE account_id = %s", (acc["id"],))
        cur.execute("DELETE FROM client_locations WHERE account_id = %s", (acc["id"],))
        cur.execute(
            """
            UPDATE accounts
            SET phone = %s, email = '', email_verified = FALSE, address = '', dob = '',
                emergency_name = '', emergency_phone = '', medical_notes = '',
                profile_pic_url = '', is_blocked = TRUE, account_status = 'Deleted',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (f"ARCHIVED_{acc['id']}", acc["id"]),
        )

    session.clear()
    flash("Your account and personal data have been permanently deleted.", "success")
    if _wants_json():
        return jsonify({"success": True, "message": "Your account has been deleted successfully.", "redirect": url_for("index")})
    return redirect(url_for("index"))


@login_required
def profile_update_password():
    current_role = session.get("role")
    new_password = request.form.get("new_password") or ""
    confirm_password = request.form.get("confirm_password") or ""

    if len(new_password) < 6:
        flash("Password must be at least 6 characters long.", "danger")
        return redirect(url_for("profile_page"))
    if new_password != confirm_password:
        flash("New passwords do not match.", "danger")
        return redirect(url_for("profile_page"))

    if current_role == "trainer":
        trainer_user = session.get("trainer_username") or ""
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE trainers SET password_hash = %s, updated_at = CURRENT_TIMESTAMP WHERE LOWER(username) = LOWER(%s)", (hash_password(new_password), trainer_user))
        flash("Trainer password updated successfully!", "success")
    else:
        flash("Security settings updated successfully!", "success")
    return redirect(url_for("profile_page"))


def api_my_id_card():
    if "user_name" not in session:
        return jsonify({"error": "Not logged in"}), 401

    role = session.get("role", "guest")
    user_name = session.get("user_name", "")
    id_number = session.get("id_number", "")
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    photo = None
    title = "SwimTrackPro Swimmer"
    email = ""
    address = ""
    role_type = "ATHLETE"
    skill_or_exp = ""
    emergency = ""
    status = "Active"
    facility = "Home / Apartment Pool (Doorstep Coaching)"

    if role == "admin":
        title = "Super Admin • Central Administration"
        role_type = "SUPER ADMIN"
        skill_or_exp = "Lead Administrator"
        photo = get_setting("admin_profile_pic", "") or None
    elif role == "trainer":
        role_type = "COACH"
        t = trainer_repo.get_trainer_by_username(session.get("trainer_username") or user_name)
        if t:
            phone = t.get("phone") or phone
            email = t.get("email") or ""
            address = t.get("residence_location") or ""
            title = t.get("professional_title") or "Senior Swimming Coach"
            skill_or_exp = f"{t.get('experience') or '5+ yrs'} Exp • {t.get('qualification') or 'Certified'}"
            status = t.get("profile_approval_status") or "Approved"
            photo = t.get("profile_pic_url") or None
            id_number = t.get("id_number") or id_number
    else:
        acc = account_repo.find_account_by_phone(phone) if phone else None
        if acc:
            email = acc.get("email") or ""
            addr_parts = [p for p in [acc.get("address"), acc.get("city"), acc.get("state")] if p]
            address = ", ".join(addr_parts)
            facility = acc.get("preferred_location") or facility
            skill_level = acc.get("skill_level") or "Swimmer"
            title = f"{skill_level} Swimmer"
            skill_or_exp = f"{skill_level} • Doorstep Training"
            if acc.get("emergency_name") or acc.get("emergency_phone"):
                emergency = f"{acc.get('emergency_name') or 'Emergency'}: {acc.get('emergency_phone') or ''}".strip(": ")
            status = acc.get("account_status") or "Active"
            photo = acc.get("profile_pic_url") or None
            id_number = acc.get("id_number") or id_number

    return jsonify({
        "name": user_name.title(),
        "title": title,
        "id_number": id_number,
        "phone": phone,
        "email": email,
        "address": address,
        "photo": photo,
        "role": role,
        "role_type": role_type,
        "skill_or_exp": skill_or_exp,
        "emergency": emergency,
        "status": status,
        "facility": facility,
        "member_since": "2026",
    })


def api_upload_id_card_photo():
    if "user_name" not in session:
        return jsonify({"error": "Not logged in"}), 401
    file = request.files.get("profile_pic")
    if not file or not file.filename:
        return jsonify({"error": "No file selected."}), 400

    role = session.get("role", "guest")
    target_id = (request.form.get("target_id_number") or "").strip().upper()
    is_admin_target = role == "admin" and bool(target_id) and target_id != "STPA0001"

    folder_role = "trainer" if (is_admin_target and target_id.startswith("STPC")) else ("guest" if is_admin_target else role)
    cloud_url = upload_image(file, folder=f"swimtrackpro/{folder_role}_id_cards")
    if not cloud_url:
        return jsonify({"error": "Failed to upload image to Cloudinary"}), 500

    if is_admin_target:
        if target_id.startswith("STPC"):
            with db_cursor(commit=True) as cur:
                cur.execute("UPDATE trainers SET profile_pic_url = %s WHERE UPPER(id_number) = %s", (cloud_url, target_id))
            invalidate_cache("coaches:")
        else:
            with db_cursor(commit=True) as cur:
                cur.execute("UPDATE accounts SET profile_pic_url = %s WHERE UPPER(id_number) = %s", (cloud_url, target_id))
    elif role == "trainer":
        trainer_user = session.get("trainer_username") or ""
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE trainers SET profile_pic_url = %s WHERE LOWER(username) = LOWER(%s)", (cloud_url, trainer_user))
        invalidate_cache("coaches:")
        session["profile_pic_url"] = cloud_url
    elif role == "admin":
        set_setting("admin_profile_pic", cloud_url)
        session["profile_pic_url"] = cloud_url
    else:
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE accounts SET profile_pic_url = %s WHERE phone = %s", (cloud_url, phone))
        session["profile_pic_url"] = cloud_url

    return jsonify({"success": True, "photo": cloud_url})


def api_remove_id_card_photo():
    if "user_name" not in session:
        return jsonify({"error": "Not logged in"}), 401

    role = session.get("role", "guest")
    target_id = (request.form.get("target_id_number") or (request.get_json(silent=True) or {}).get("target_id_number") or "").strip().upper()
    is_admin_target = role == "admin" and bool(target_id) and target_id != "STPA0001"
    old_url = ""

    if is_admin_target:
        with db_cursor(commit=True) as cur:
            if target_id.startswith("STPC"):
                cur.execute("SELECT COALESCE(profile_pic_url, '') FROM trainers WHERE UPPER(id_number) = %s", (target_id,))
                row = cur.fetchone()
                old_url = row[0] if row else ""
                cur.execute("UPDATE trainers SET profile_pic_url = '' WHERE UPPER(id_number) = %s", (target_id,))
                invalidate_cache("coaches:")
            else:
                cur.execute("SELECT COALESCE(profile_pic_url, '') FROM accounts WHERE UPPER(id_number) = %s", (target_id,))
                row = cur.fetchone()
                old_url = row[0] if row else ""
                cur.execute("UPDATE accounts SET profile_pic_url = '' WHERE UPPER(id_number) = %s", (target_id,))
    elif role == "trainer":
        trainer_user = session.get("trainer_username") or ""
        t = trainer_repo.get_trainer_by_username(trainer_user)
        old_url = (t or {}).get("profile_pic_url") or ""
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE trainers SET profile_pic_url = '' WHERE LOWER(username) = LOWER(%s)", (trainer_user,))
        invalidate_cache("coaches:")
        session["profile_pic_url"] = ""
    elif role == "admin":
        old_url = get_setting("admin_profile_pic", "")
        set_setting("admin_profile_pic", "")
        session["profile_pic_url"] = ""
    else:
        phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
        acc = account_repo.find_account_by_phone(phone) if phone else None
        old_url = (acc or {}).get("profile_pic_url") or ""
        with db_cursor(commit=True) as cur:
            cur.execute("UPDATE accounts SET profile_pic_url = '' WHERE phone = %s", (phone,))
        session["profile_pic_url"] = ""

    if old_url and old_url.startswith("http"):
        delete_image(old_url)
    return jsonify({"success": True})


def verify_id_credential(id_number=None):
    target_id = (id_number or request.args.get("id", "")).strip().upper()
    if not target_id:
        flash("Please enter an ID number to verify.", "info")
        return redirect(url_for("index"))

    holder_name = None
    role_type = "Verified Member"
    title = "SwimTrackPro Credential Holder"
    status = "Active"
    photo = None

    with db_cursor() as cur:
        cur.execute(
            "SELECT name, professional_title, profile_approval_status, is_blocked, profile_pic_url FROM trainers WHERE UPPER(id_number) = %s",
            (target_id,),
        )
        t_row = cur.fetchone()
        if t_row:
            holder_name = t_row[0]
            title = t_row[1] or "Doorstep Swimming Coach"
            role_type = "Official Swimming Coach"
            status = "Suspended" if t_row[3] else (t_row[2] or "Approved & Active")
            photo = t_row[4] or None
        else:
            cur.execute(
                "SELECT owner_name, skill_level, preferred_location, account_status, profile_pic_url FROM accounts WHERE UPPER(id_number) = %s",
                (target_id,),
            )
            a_row = cur.fetchone()
            if a_row:
                holder_name = a_row[0]
                role_type = "Registered Athlete / Swimmer"
                title = f"{a_row[1] or 'Registered'} Swimmer • {a_row[2] or 'Doorstep Coaching'}"
                status = a_row[3] or "Active"
                photo = a_row[4] or None
            elif target_id.startswith("STPA"):
                holder_name = "Super Admin"
                role_type = "Platform Administration"
                title = "Central Technical Administration"
                status = "Authorized"
                photo = get_setting("admin_profile_pic", "") or None

    return render_template(
        "verify_id.html",
        id_number=target_id,
        holder_name=holder_name or "Official Member",
        role_type=role_type,
        title=title,
        status=status,
        photo=photo,
        verified_at=datetime.now().strftime("%d %b %Y, %I:%M %p"),
    )


SEO_PAGES = {
    "swimming-coaches-hyderabad": {
        "title": "Swimming Coaches in Hyderabad | SwimTrackPro",
        "h1": "Find Elite Swimming Coaches in Hyderabad",
        "description": "Certified swimming coaches in Hyderabad who travel directly to your home, apartment, or society pool.",
        "content_html": "<p>SwimTrackPro does not own pools — our certified coaches come to your apartment, villa, or society pool anywhere in Hyderabad.</p><ul><li>Certified &amp; verified coaches</li><li>Flexible doorstep timings</li><li>1-on-1 &amp; small family batches</li></ul>",
    },
    "swimming-classes-hyderabad": {
        "title": "Private Swimming Classes in Hyderabad | SwimTrackPro",
        "h1": "Premium Swimming Classes at Your Pool",
        "description": "Book private swimming classes in Hyderabad at your own apartment or community pool.",
        "content_html": "<p>Skip traffic and learn comfortably at your residential pool with structured stroke, survival, and fitness training.</p>",
    },
    "swimming-coach-gachibowli": {
        "title": "Swimming Coach in Gachibowli, Hyderabad | SwimTrackPro",
        "h1": "Private Swimming Coach in Gachibowli",
        "description": "Dedicated swimming coaches in Gachibowli who reach your residential society pool.",
        "content_html": "<p>Private coaches covering apartments and gated communities across Gachibowli and Financial District.</p>",
    },
    "private-swimming-coaching": {
        "title": "Private Swimming Coaching | Doorstep Trainers | SwimTrackPro",
        "h1": "Exclusive Doorstep Swimming Coaching",
        "description": "1-on-1 private swimming instruction at your own pool.",
        "content_html": "<p>Personalized coaching focused on breathing, technique, water safety, and endurance at your pool.</p>",
    },
    "kids-swimming-classes-hyderabad": {
        "title": "Kids Swimming Classes in Hyderabad | Safe & Fun | SwimTrackPro",
        "h1": "Kids Swimming Classes at Your Society Pool",
        "description": "Safe, engaging kids swimming coaching conducted in the comfort of your community pool.",
        "content_html": "<p>Child-friendly certified coaches focus on water safety, confidence, and foundational strokes right at your own pool deck.</p>",
    },
}


def register_general_routes(app):
    """Register profile, admin directory/gallery/pricing, feedback, ID verification, and SEO routes."""
    app.add_url_rule("/about-trainer", endpoint="about_trainer", view_func=about_trainer)
    app.add_url_rule("/pages/about-trainer", endpoint="pages_about_trainer", view_func=about_trainer)
    app.add_url_rule("/trainer/update_profile", endpoint="update_trainer_profile", view_func=update_trainer_profile, methods=["POST"])
    app.add_url_rule("/help", endpoint="help_page", view_func=help_page)
    app.add_url_rule("/pages/help", endpoint="pages_help", view_func=help_page)
    app.add_url_rule("/about-swimming", endpoint="about_swimming", view_func=about_swimming)
    app.add_url_rule("/pages/about-swimming", endpoint="pages_about_swimming", view_func=about_swimming)
    app.add_url_rule("/about", endpoint="about_page", view_func=about_page)
    app.add_url_rule("/pages/about", endpoint="pages_about", view_func=about_page)
    app.add_url_rule("/promo", endpoint="marketing_materials", view_func=marketing_materials)
    app.add_url_rule("/pages/promo", endpoint="pages_promo", view_func=marketing_materials)
    app.add_url_rule("/faq", endpoint="faq_page", view_func=faq_page)
    app.add_url_rule("/pages/faq", endpoint="pages_faq", view_func=faq_page)

    app.add_url_rule("/profile", endpoint="profile_page", view_func=profile_page, methods=["GET", "POST"])
    app.add_url_rule("/pages/profile", endpoint="pages_profile", view_func=profile_page, methods=["GET", "POST"])
    app.add_url_rule("/trainer/save_slots", endpoint="save_trainer_slots", view_func=save_trainer_slots, methods=["POST"])
    app.add_url_rule("/profile/update_password", endpoint="profile_update_password", view_func=profile_update_password, methods=["POST"])
    app.add_url_rule("/profile/upload-photo", endpoint="profile_upload_photo", view_func=profile_upload_photo, methods=["POST"])
    app.add_url_rule("/logout", endpoint="logout", view_func=logout)

    app.add_url_rule("/update_notice", endpoint="update_notice", view_func=update_notice, methods=["POST"])
    app.add_url_rule("/admin/update_package", endpoint="update_package", view_func=update_package, methods=["POST"])
    app.add_url_rule("/admin/update_promotion", endpoint="update_promotion", view_func=update_promotion, methods=["POST"])
    app.add_url_rule("/admin/toggle_promotion", endpoint="toggle_promotion", view_func=toggle_promotion, methods=["POST"])
    app.add_url_rule("/admin/approve_trainer/<username>", endpoint="approve_trainer", view_func=approve_trainer, methods=["POST"])
    app.add_url_rule("/admin/reject_trainer/<username>", endpoint="reject_trainer", view_func=reject_trainer, methods=["POST"])
    app.add_url_rule("/admin/verify_trainer_proof/<username>", endpoint="verify_trainer_proof", view_func=verify_trainer_proof, methods=["POST"])
    app.add_url_rule("/admin/trainer/verify_proof", endpoint="verify_trainer_proof_alt", view_func=verify_trainer_proof_alt, methods=["POST"])
    app.add_url_rule("/admin/delete_booking/<booking_id>", endpoint="admin_delete_booking", view_func=admin_delete_booking, methods=["POST"])
    app.add_url_rule("/admin/assign_coach/<booking_id>", endpoint="assign_coach", view_func=assign_coach, methods=["POST"])
    app.add_url_rule("/coach/feedback/<trainer_username>", endpoint="submit_coach_feedback", view_func=submit_coach_feedback, methods=["POST"])
    app.add_url_rule("/api/feedback/dismiss", endpoint="dismiss_feedback_prompt", view_func=dismiss_feedback_prompt, methods=["POST"])
    app.add_url_rule("/api/analytics/event", endpoint="track_visitor_event", view_func=track_visitor_event, methods=["POST"])
    app.add_url_rule("/api/terms/accept", endpoint="accept_updated_terms", view_func=accept_updated_terms, methods=["POST"])
    app.add_url_rule("/admin/toggle_block_trainer/<username>", endpoint="toggle_block_trainer", view_func=toggle_block_trainer, methods=["POST"])
    app.add_url_rule("/admin/toggle_trainer_availability/<username>", endpoint="admin_toggle_trainer_availability", view_func=admin_toggle_trainer_availability, methods=["POST"])
    app.add_url_rule("/api/trainer/availability", endpoint="api_trainer_availability", view_func=api_trainer_availability, methods=["POST"])
    app.add_url_rule("/api/v1/trainer/availability", endpoint="api_v1_trainer_availability", view_func=api_trainer_availability, methods=["POST"])
    app.add_url_rule("/api/trainer/locations", endpoint="api_trainer_locations", view_func=api_trainer_locations, methods=["GET", "POST"])
    app.add_url_rule("/api/trainer/locations/<int:loc_id>/toggle", endpoint="api_trainer_location_toggle", view_func=api_trainer_location_toggle, methods=["POST"])
    app.add_url_rule("/api/trainer/locations/<int:loc_id>", endpoint="api_trainer_location_delete", view_func=api_trainer_location_delete, methods=["DELETE"])
    app.add_url_rule("/api/trainer/locations/<int:loc_id>/delete", endpoint="api_trainer_location_delete_post", view_func=api_trainer_location_delete, methods=["POST"])
    app.add_url_rule("/admin/toggle_block_student/<phone>", endpoint="toggle_block_student", view_func=toggle_block_student, methods=["POST"])
    app.add_url_rule("/admin/delete_student/<phone>", endpoint="delete_student", view_func=delete_student, methods=["POST"])
    app.add_url_rule("/admin/edit_student/<phone>", endpoint="edit_student", view_func=edit_student, methods=["POST"])
    app.add_url_rule("/admin/edit_trainer/<username>", endpoint="edit_trainer", view_func=edit_trainer, methods=["POST"])
    app.add_url_rule("/admin/delete_trainer_image/<username>", endpoint="delete_trainer_image", view_func=delete_trainer_image, methods=["POST"])
    app.add_url_rule("/admin/carousel/upload", endpoint="upload_carousel_image", view_func=upload_carousel_image, methods=["POST"])
    app.add_url_rule("/admin/carousel/delete/<int:img_id>", endpoint="delete_carousel_image", view_func=delete_carousel_image, methods=["POST"])

    app.add_url_rule("/api/pricing/quote", endpoint="get_pricing_quote_api", view_func=get_pricing_quote_api, methods=["GET", "POST"])
    app.add_url_rule("/api/v1/pricing/quote", endpoint="api_v1_pricing_quote", view_func=get_pricing_quote_api, methods=["GET", "POST"])
    app.add_url_rule("/api/pricing/config", endpoint="get_pricing_config_api", view_func=get_pricing_config_api, methods=["GET"])
    app.add_url_rule("/api/v1/pricing", endpoint="api_v1_pricing", view_func=get_pricing_config_api, methods=["GET"])
    app.add_url_rule("/admin/pricing/update", endpoint="admin_update_pricing", view_func=admin_update_pricing, methods=["POST"])
    app.add_url_rule("/account/delete", endpoint="delete_account", view_func=delete_account, methods=["POST"])
    app.add_url_rule("/admin/gallery/upload", endpoint="admin_gallery_upload", view_func=admin_gallery_upload, methods=["POST"])
    app.add_url_rule("/admin/gallery/toggle_publish/<int:photo_id>", endpoint="admin_gallery_toggle_publish", view_func=admin_gallery_toggle_publish, methods=["POST"])
    app.add_url_rule("/admin/gallery/delete/<int:photo_id>", endpoint="admin_gallery_delete", view_func=admin_gallery_delete, methods=["POST"])
    app.add_url_rule("/admin/gallery/bulk-action", endpoint="admin_gallery_bulk_action", view_func=admin_gallery_bulk_action, methods=["POST"])

    app.add_url_rule("/api/my_id_card", endpoint="api_my_id_card", view_func=api_my_id_card, methods=["GET"])
    app.add_url_rule("/api/upload_id_card_photo", endpoint="api_upload_id_card_photo", view_func=api_upload_id_card_photo, methods=["POST"])
    app.add_url_rule("/api/remove_id_card_photo", endpoint="api_remove_id_card_photo", view_func=api_remove_id_card_photo, methods=["POST"])
    app.add_url_rule("/verify_id", endpoint="verify_id", view_func=verify_id_credential, methods=["GET"])
    app.add_url_rule("/verify_id/<id_number>", endpoint="verify_id_credential", view_func=verify_id_credential, methods=["GET"])

    for slug, page_data in SEO_PAGES.items():
        def _seo_view(data=page_data, s=slug):
            return render_template("seo_landing.html", page_data=data, page_slug=s)
        _seo_view.__name__ = f"seo_landing_{slug.replace('-', '_')}"
        app.add_url_rule(f"/{slug}", view_func=_seo_view)

    @app.route("/service-worker.js")
    def service_worker():
        resp = send_from_directory("static", "service-worker.js", mimetype="application/javascript")
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp

    @app.route("/robots.txt")
    def robots_txt():
        return Response(
            "User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /dashboard\nDisallow: /api/\nDisallow: /profile\nSitemap: https://swimtrackpro.onrender.com/sitemap.xml",
            mimetype="text/plain",
        )

    @app.route("/sitemap.xml")
    def sitemap_xml():
        urls = [
            "https://swimtrackpro.onrender.com/",
            "https://swimtrackpro.onrender.com/about-swimming",
            "https://swimtrackpro.onrender.com/about",
            "https://swimtrackpro.onrender.com/help",
            "https://swimtrackpro.onrender.com/register",
        ] + [f"https://swimtrackpro.onrender.com/{s}" for s in SEO_PAGES]
        items = "\n".join(f"  <url>\n    <loc>{u}</loc>\n    <changefreq>weekly</changefreq>\n    <priority>0.8</priority>\n  </url>" for u in urls)
        return Response(f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{items}\n</urlset>', mimetype="application/xml")
