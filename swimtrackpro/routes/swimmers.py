"""Swimmer management routes backed by normalized accounts & students tables."""

from flask import flash, redirect, request, session, url_for

from core.auth import login_required
from core.db import db_cursor
from core.security import clean_phone
from repositories import account_repo


def _add_swimmer():
    if session.get("role") == "trainer":
        flash("Trainer cannot add swimmers directly")
        return redirect(url_for("index"))

    name = (request.form.get("name") or "").strip()
    if not name:
        flash("Swimmer name required")
        return redirect(url_for("index"))

    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    owner_name = (session.get("user_name") or "").strip()
    if not phone:
        flash("Please sign in with a valid mobile number first.", "danger")
        return redirect(url_for("index"))

    acc = account_repo.get_or_create_guest_account(phone, owner_name)
    existing = account_repo.get_students_for_account(acc["id"])
    if any((s["name"] or "").strip().lower() == name.lower() for s in existing):
        return redirect(url_for("index", swimmer_exists="true"))

    account_repo.ensure_student(acc["id"], name)
    return redirect(url_for("booking_page"))


def _delete_swimmer(name):
    phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
    acc = account_repo.find_account_by_phone(phone) if phone else None
    if not acc:
        return redirect(url_for("booking_page"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT id FROM students
            WHERE account_id = %s AND LOWER(TRIM(student_name)) = LOWER(TRIM(%s))
            """,
            (acc["id"], name),
        )
        student_rows = cur.fetchall()
        student_ids = [r[0] for r in student_rows]
        if student_ids:
            cur.execute("DELETE FROM bookings WHERE account_id = %s AND student_id = ANY(%s)", (acc["id"], student_ids))
            cur.execute("DELETE FROM students WHERE id = ANY(%s)", (student_ids,))

    return redirect(url_for("booking_page"))


def register_swimmer_routes(app, *, get_pg_connection=None, load_data=None):
    """Register swimmer add/delete routes (accepts legacy kwargs gracefully)."""
    app.add_url_rule("/add_swimmer", endpoint="add_swimmer", view_func=login_required(_add_swimmer), methods=["POST"])
    app.add_url_rule("/delete_swimmer/<name>", endpoint="delete_swimmer", view_func=login_required(_delete_swimmer), methods=["POST"])
