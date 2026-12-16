"""Unit & integration tests for Terms & Conditions versioning, Swimmer consent checkbox, and update overlay."""

from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from core.config import Config
from core.db import db_cursor
from core.security import hash_password
from tests.config import ADMIN_PASSWORD, ADMIN_USERNAME, SAMPLE_COACH_USERNAME
from tests.pages import LoginPage


def _future_date(days=12):
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=days)).strftime("%Y-%m-%d")


def test_terms_version_date_and_swimmer_checkbox_rendered(client, cleanup_phones):
    terms_html = client.get("/terms-agreement").get_data(as_text=True)
    assert Config.CURRENT_TERMS_VERSION in terms_html
    assert Config.CURRENT_TERMS_UPDATED_AT in terms_html

    landing_html = client.get("/").get_data(as_text=True)
    assert 'id="qbConsentCheck"' in landing_html
    assert 'name="consent_accepted"' in landing_html
    assert 'name="require_consent"' in landing_html
    assert Config.CURRENT_TERMS_VERSION in landing_html

    test_phone = "9990005544"
    cleanup_phones.append(test_phone)
    LoginPage(client).login_guest("Checkbox Check Swimmer", test_phone)
    booking_html = client.get("/booking").get_data(as_text=True)
    assert 'id="bookingConsentCheck"' in booking_html
    assert 'name="require_consent"' in booking_html
    assert Config.CURRENT_TERMS_VERSION in booking_html


def test_swimmer_booking_requires_and_persists_terms_consent(client, cleanup_phones):
    test_phone = "9990005566"
    cleanup_phones.append(test_phone)
    target_date = _future_date(14)

    base_payload = {
        "student": "Consent Swimmer",
        "phone": test_phone,
        "package": "Single",
        "date": target_date,
        "time": "07:00 AM",
        "location": "Consent Test Pool, Kondapur",
        "trainer_username": SAMPLE_COACH_USERNAME,
        "persons": "1",
        "require_consent": "true",
        "is_ajax": "true",
    }

    with patch("swimtrackpro.routes.bookings.send_booking_confirmation_email"), \
         patch("swimtrackpro.routes.bookings.send_booking_alert_email"):
        rejected = client.post("/book", data=base_payload)
        assert rejected.status_code == 400
        assert "terms & conditions" in rejected.get_json()["error"].lower()

        accepted_payload = dict(base_payload, consent_accepted="on")
        ok_resp = client.post("/book", data=accepted_payload)
        assert ok_resp.status_code == 200
        assert ok_resp.get_json()["success"] is True

    with db_cursor() as cur:
        cur.execute(
            "SELECT consent_accepted, consent_version, consent_accepted_at FROM accounts WHERE phone = %s",
            (test_phone,),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] is True
        assert row[1] == Config.CURRENT_TERMS_VERSION
        assert row[2] is not None


def test_logged_in_guest_and_trainer_reacceptance_overlay_lifecycle(client, cleanup_phones, monkeypatch):
    test_phone = "9990005577"
    coach_user = "test_terms_coach_1"
    cleanup_phones.append(test_phone)

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM trainers WHERE username = %s", (coach_user,))
        cur.execute(
            """
            INSERT INTO trainers (username, password_hash, name, is_approved, consent_accepted, consent_version)
            VALUES (%s, %s, 'Coach Consent Test', TRUE, TRUE, 'v1.0')
            """,
            (coach_user, hash_password("TestPass123!")),
        )

    try:
        # 1. Guest logs in without prior consent -> sees blocking overlay
        LoginPage(client).login_guest("Consent Overlay Guest", test_phone)
        html_before = client.get("/").get_data(as_text=True)
        assert 'id="termsReacceptModal"' in html_before
        assert Config.CURRENT_TERMS_VERSION in html_before
        assert Config.CURRENT_TERMS_UPDATED_AT in html_before
        assert 'href="/logout"' in html_before

        # Reading /terms-agreement directly should NOT show blocking modal on top of Terms itself
        terms_direct = client.get("/terms-agreement").get_data(as_text=True)
        assert 'id="termsReacceptModal"' not in terms_direct

        # 2. Reject unchecked acceptance -> 400
        bad_accept = client.post("/api/terms/accept", json={"accepted": False})
        assert bad_accept.status_code == 400

        # 3. Accept current version -> persists in DB & hides overlay on subsequent visits
        good_accept = client.post("/api/terms/accept", json={"accepted": True})
        assert good_accept.status_code == 200
        assert good_accept.get_json()["consent_version"] == Config.CURRENT_TERMS_VERSION

        html_after = client.get("/").get_data(as_text=True)
        assert 'id="termsReacceptModal"' not in html_after

        # Accepted guest visiting /booking doesn't see duplicate checkbox gate
        booking_html = client.get("/booking").get_data(as_text=True)
        assert 'id="bookingConsentCheck"' not in booking_html

        # 4. Bump Terms version -> already logged-in guest immediately sees updated overlay!
        monkeypatch.setattr(Config, "CURRENT_TERMS_VERSION", "v2.1")
        monkeypatch.setattr(Config, "CURRENT_TERMS_UPDATED_AT", "20 Dec 2026")

        html_bumped = client.get("/").get_data(as_text=True)
        assert 'id="termsReacceptModal"' in html_bumped
        assert "v2.1" in html_bumped
        assert "20 Dec 2026" in html_bumped

        reaccept = client.post("/api/terms/accept", json={"accepted": True})
        assert reaccept.status_code == 200
        assert reaccept.get_json()["consent_version"] == "v2.1"
        assert 'id="termsReacceptModal"' not in client.get("/").get_data(as_text=True)

        # 5. Trainer with older consent_version sees overlay and can accept
        client.get("/logout")
        LoginPage(client).login_trainer(coach_user, "TestPass123!")
        coach_dash = client.get("/").get_data(as_text=True)
        assert 'id="termsReacceptModal"' in coach_dash
        assert "v2.1" in coach_dash

        coach_accept = client.post("/api/terms/accept", json={"accepted": True})
        assert coach_accept.status_code == 200
        assert 'id="termsReacceptModal"' not in client.get("/").get_data(as_text=True)

        with db_cursor() as cur:
            cur.execute("SELECT consent_version FROM trainers WHERE username = %s", (coach_user,))
            assert cur.fetchone()[0] == "v2.1"

        # 6. Admin is NEVER blocked by Terms overlay
        client.get("/logout")
        LoginPage(client).login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
        admin_dash = client.get("/").get_data(as_text=True)
        assert 'id="termsReacceptModal"' not in admin_dash
    finally:
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM trainers WHERE username = %s", (coach_user,))
