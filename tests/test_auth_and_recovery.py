"""POM Tests: Authentication, Phone Status Check, Password Security, and Guest OTP Recovery."""

from datetime import datetime, timedelta
from unittest.mock import patch

from core.db import db_cursor
from core.security import hash_password, verify_password
from tests.config import ADMIN_PASSWORD, ADMIN_USERNAME, SAMPLE_COACH_USERNAME, SAMPLE_GUEST_NAME, SAMPLE_GUEST_PHONE
from tests.pages import GuestRecoveryPage, LoginPage


def test_landing_pages_and_no_pii_leak(client):
    page = LoginPage(client)
    for resp in (page.open(), page.open_canonical()):
        assert resp.status_code == 200
        html = page.html(resp)
        assert "SwimTrackPro" in html
        assert "window.allBookingsData = []" in html


def test_guest_login_and_logout_headers(client):
    page = LoginPage(client)
    resp = page.login_guest(SAMPLE_GUEST_NAME, SAMPLE_GUEST_PHONE)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")

    home_resp = page.open()
    assert home_resp.status_code == 200
    assert "no-store" in home_resp.headers.get("Cache-Control", "")

    out = page.logout()
    assert out.status_code == 302


def test_password_hash_and_legacy_upgrade():
    hashed = hash_password("secret123")
    ok, needs_upgrade = verify_password(hashed, "secret123")
    assert ok is True
    assert needs_upgrade is False

    ok_bad, _ = verify_password(hashed, "wrong")
    assert ok_bad is False

    ok_leg, needs_leg_upgrade = verify_password("legacy_plain", "legacy_plain")
    assert ok_leg is True
    assert needs_leg_upgrade is True


def test_admin_and_trainer_login_validation(client):
    page = LoginPage(client)
    bad = page.login_admin(ADMIN_USERNAME, "wrong_pass_999")
    assert bad.status_code == 302
    assert "role=admin" in bad.headers["Location"]

    good = page.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    assert good.status_code == 302
    assert good.headers["Location"].endswith("/")
    page.logout()

    # Unknown coach fails cleanly
    bad_coach = page.login_trainer(SAMPLE_COACH_USERNAME, "definitely_wrong_password")
    assert bad_coach.status_code == 302
    assert "role=trainer" in bad_coach.headers["Location"]


def test_guest_phone_status_and_otp_recovery_flow(client, cleanup_phones):
    test_phone = "9990001122"
    cleanup_phones.append(test_phone)
    login_page = LoginPage(client)
    rec_page = GuestRecoveryPage(client)

    # New phone check
    status_new = login_page.check_phone_status(test_phone)
    assert status_new.status_code == 200
    assert status_new.get_json()["status"] == "new"

    # Unknown lookup returns found=False, 404
    missing = rec_page.lookup(test_phone)
    assert missing.status_code == 404
    assert missing.get_json()["found"] is False

    # Seed guest without email via normal guest login
    login_page.login_guest("Recovery Swimmer", test_phone)
    login_page.logout()

    found = rec_page.lookup(test_phone)
    assert found.status_code == 200
    f_json = found.get_json()
    assert f_json["found"] is True
    assert f_json["has_email"] is False

    # Send OTP with new email (mock Brevo/SMTP sync mail returning bool)
    with patch("swimtrackpro.routes.authentication.send_email_sync", return_value=True), \
         patch("swimtrackpro.routes.authentication.send_email", return_value=None):
        sent = rec_page.send_otp(test_phone, "test_stp_v2_rec@example.com")
        assert sent.status_code == 200
        assert sent.get_json()["success"] is True

        with db_cursor() as cur:
            cur.execute(
                "SELECT otp FROM password_reset_otps WHERE LOWER(email) = 'test_stp_v2_rec@example.com' ORDER BY id DESC LIMIT 1"
            )
            otp_val = cur.fetchone()[0]

        verified = rec_page.verify_otp(test_phone, otp_val, "test_stp_v2_rec@example.com")
        assert verified.status_code == 200
        v_json = verified.get_json()
        assert v_json["success"] is True
        assert v_json["email_saved_new"] is True
        assert v_json["login_details"]["phone"] == test_phone
        assert v_json["login_details"]["email"] == "test_stp_v2_rec@example.com"
