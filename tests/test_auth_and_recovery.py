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

    # Unknown coach fails cleanly and modal must remain open without auto-closing
    bad_coach = page.login_trainer(SAMPLE_COACH_USERNAME, "definitely_wrong_password")
    assert bad_coach.status_code == 302
    assert "role=trainer" in bad_coach.headers["Location"]
    bad_coach_html = client.get(bad_coach.headers["Location"]).get_data(as_text=True)
    assert 'id="loginModalFlashMessage"' in bad_coach_html
    assert "Invalid trainer credentials" in bad_coach_html
    assert "bsModal.hide()" not in bad_coach_html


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


def test_sliding_five_day_inactivity_session_expiry(client, cleanup_phones):
    import time
    from core.config import Config

    assert Config.PERMANENT_SESSION_DAYS == 5
    test_phone = "9990008899"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    login.login_guest("Idle Tester", test_phone)

    # 1. Activity after 4 days (< 5 days): session survives & refreshes last_activity
    four_days_ago = int(time.time()) - (4 * 86400)
    with client.session_transaction() as sess:
        sess["last_activity"] = four_days_ago
    assert client.get("/booking").status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("user_name")
        assert int(sess["last_activity"]) > four_days_ago + 3600

    # 2. No activity for 6 days (>= 5 days / 120 hours): session expires cleanly
    six_days_ago = int(time.time()) - (6 * 86400)
    with client.session_transaction() as sess:
        sess["last_activity"] = six_days_ago

    expired_api = client.get("/api/v1/notices")
    assert expired_api.status_code == 401
    assert "inactivity" in expired_api.get_json()["error"].lower()

    # Subsequent protected HTML route requires fresh login
    assert client.get("/booking").status_code == 302


def test_coach_registration_terms_modal_isolation(client):
    reg_html = client.get("/register").get_data(as_text=True)
    assert 'id="coachTermsModal"' in reg_html
    assert "openCoachTermsModal(event)" in reg_html
    assert "closeCoachTermsModal()" in reg_html
    assert "bootstrap.bundle.min.js" in reg_html
    assert 'id="coachTermsAgreementLink" onclick="openCoachTermsModal(event)"' in reg_html

    terms_html = client.get("/terms-agreement").get_data(as_text=True)
    assert "closeTermsAgreementView(this)" in terms_html
    assert "Version v2.0" in terms_html
    assert "Technology Intermediary Only" in terms_html
    assert "drowning/sinking" in terms_html
    assert "No Intervention in Disputes" in terms_html

    landing_html = client.get("/").get_data(as_text=True)
    assert "const targetPaths = ['/about', '/help', '/about-swimming', '/faq', '/terms-agreement'];" in landing_html
    assert 'id="qbConsentCheck"' in landing_html
    assert "site-footer-section" in landing_html

    for non_landing_route in ("/register", "/booking", "/terms-agreement", "/about", "/faq"):
        page_html = client.get(non_landing_route).get_data(as_text=True)
        assert "site-footer-section" not in page_html, f"Footer must not render on {non_landing_route}"
