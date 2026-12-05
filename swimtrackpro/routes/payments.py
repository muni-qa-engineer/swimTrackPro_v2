"""Payment verification and trainer payout settings routes."""

import os
from flask import flash, redirect, request, session, url_for
from werkzeug.utils import secure_filename

from core.auth import login_required, trainer_required
from core.cache import invalidate_cache
from core.db import db_cursor
from core.security import clean_phone
from repositories import account_repo
from services.cloudinary_service import upload_image

_STATUS_LABEL_TO_CANONICAL = {
    "not paid": "not_paid",
    "not_paid": "not_paid",
    "unpaid": "not_paid",
    "pending verification": "pending_verification",
    "pending_verification": "pending_verification",
    "paid": "paid",
}


@login_required
def update_payment_status(booking_id):
    new_status = (request.form.get("status") or "").strip()
    canonical = _STATUS_LABEL_TO_CANONICAL.get(new_status.lower())
    if not canonical:
        flash("Invalid payment status selected")
        return redirect(url_for("index"))

    role = session.get("role", "guest")
    proof_url = ""
    proof_file = request.files.get("payment_proof") or request.files.get("payment_screenshot")
    if proof_file and proof_file.filename:
        proof_url = upload_image(proof_file, folder="swimtrackpro/payments/proofs") or ""

    with db_cursor(commit=True) as cur:
        cur.execute("ALTER TABLE bookings ADD COLUMN IF NOT EXISTS payment_proof_url TEXT DEFAULT ''")
        if role in ("trainer", "admin"):
            cur.execute(
                """
                UPDATE bookings
                SET payment_status = %s,
                    payment_proof_url = CASE WHEN %s <> '' THEN %s ELSE payment_proof_url END,
                    last_status_change = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (canonical, proof_url, proof_url, booking_id),
            )
        else:
            # Guests requesting "Paid" always move to pending_verification until coach/admin verifies
            guest_target = "pending_verification" if canonical == "paid" else "not_paid"
            phone = clean_phone(session.get("guest_phone") or session.get("phone") or "")
            acc = account_repo.find_account_by_phone(phone) if phone else None
            if not acc:
                flash("Account not found.", "danger")
                return redirect(url_for("index"))
            cur.execute(
                """
                UPDATE bookings
                SET payment_status = %s,
                    payment_proof_url = CASE WHEN %s <> '' THEN %s ELSE payment_proof_url END,
                    last_status_change = CURRENT_TIMESTAMP
                WHERE id = %s AND account_id = %s
                """,
                (guest_target, proof_url, proof_url, booking_id, acc["id"]),
            )

    flash("Payment status updated successfully")
    return redirect(request.referrer or url_for("payments_page"))


@trainer_required("Unauthorized access.")
def update_trainer_payment_details():
    trainer_username = (session.get("trainer_username") or session.get("user_name") or "").strip().lower()
    if not trainer_username:
        return redirect(url_for("index"))

    upi_id = (request.form.get("upi_id") or "").strip()
    account_holder_name = (request.form.get("account_holder_name") or "").strip()
    qr_file = request.files.get("qr_code")
    qr_value = None

    if qr_file and qr_file.filename:
        cloud_url = upload_image(qr_file, folder="swimtrackpro/qr_codes")
        if cloud_url:
            qr_value = cloud_url
        else:
            qr_file.seek(0)
            filename = secure_filename(f"qr_{trainer_username}_{qr_file.filename}")
            upload_dir = os.path.join("static", "uploads", "qr_codes")
            os.makedirs(upload_dir, exist_ok=True)
            qr_file.save(os.path.join(upload_dir, filename))
            qr_value = filename

    with db_cursor(commit=True) as cur:
        if qr_value:
            cur.execute(
                """
                UPDATE trainers
                SET upi_id = %s, account_holder_name = %s, qr_code = %s, updated_at = CURRENT_TIMESTAMP
                WHERE LOWER(username) = LOWER(%s)
                """,
                (upi_id, account_holder_name, qr_value, trainer_username),
            )
        else:
            cur.execute(
                """
                UPDATE trainers
                SET upi_id = %s, account_holder_name = %s, updated_at = CURRENT_TIMESTAMP
                WHERE LOWER(username) = LOWER(%s)
                """,
                (upi_id, account_holder_name, trainer_username),
            )

    invalidate_cache("coaches:")
    flash("Payment details updated successfully.")
    return redirect(url_for("payments_page"))


@login_required
def verify_admin_payment(booking_id):
    """Admin/Trainer verification endpoint for pending booking payments."""
    if session.get("role") not in ("admin", "trainer"):
        flash("Unauthorized action", "danger")
        return redirect(url_for("index"))

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            UPDATE bookings
            SET payment_status = 'paid',
                last_status_change = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (booking_id,),
        )

    flash("Payment marked as verified and paid.", "success")
    return redirect(request.referrer or url_for("index"))


def register_payments_routes(app):
    """Register payment verification and UPI configuration routes."""
    app.add_url_rule("/update_payment_status/<booking_id>", endpoint="update_payment_status", view_func=update_payment_status, methods=["POST"])
    app.add_url_rule("/admin/verify_payment/<booking_id>", endpoint="verify_admin_payment", view_func=verify_admin_payment, methods=["POST"])
    app.add_url_rule("/update_trainer_payment_details", endpoint="update_trainer_payment_details", view_func=update_trainer_payment_details, methods=["POST"])
