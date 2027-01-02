"""Unit & E2E tests for Google OAuth 2.0 Sign-In (Swimmers & Approved Coaches)."""

import urllib.parse
import uuid

from core.cache import invalidate_cache
from core.config import Config
from core.db import db_cursor
from core.security import hash_password
from repositories import account_repo
import swimtrackpro.routes.authentication as auth_routes


def test_google_button_visibility_by_config(client, monkeypatch):
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_SECRET", "")
    html_off = client.get("/").get_data(as_text=True)
    assert 'id="googleLoginBtn"' not in html_off

    monkeypatch.setattr(Config, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_SECRET", "test-client-secret")
    html_on = client.get("/").get_data(as_text=True)
    assert 'id="googleLoginBtn"' in html_on
    assert "/auth/google/login?role=guest" in html_on


def test_google_oauth_state_csrf_and_guest_onboarding_and_linking(client, monkeypatch, cleanup_phones):
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_SECRET", "test-client-secret")

    new_phone = f"91{uuid.uuid4().int % 10**8:08d}"
    existing_phone = f"92{uuid.uuid4().int % 10**8:08d}"
    cleanup_phones.extend([new_phone, existing_phone])

    email_new = f"g_new_{uuid.uuid4().hex[:6]}@test_stp_v2.local"
    email_existing = f"g_exist_{uuid.uuid4().hex[:6]}@test_stp_v2.local"
    pic_url = "https://lh3.googleusercontent.com/a/test-avatar"

    # 1. Invalid CSRF state rejected
    bad_cb = client.get("/auth/google/callback?state=wrong&code=abc")
    assert bad_cb.status_code == 302
    assert "login=true" in bad_cb.headers["Location"]

    # 2. Brand-new Google swimmer -> asked once for mobile number -> creates verified account & logs in
    auth_start = client.get("/auth/google/login?role=guest")
    assert auth_start.status_code == 302
    loc = auth_start.headers["Location"]
    assert "https://accounts.google.com/o/oauth2/v2/auth" in loc
    state_val = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["state"][0]

    monkeypatch.setattr(auth_routes, "_exchange_google_code", lambda code, uri: {"access_token": "tok_new"})
    monkeypatch.setattr(
        auth_routes,
        "_fetch_google_userinfo",
        lambda tok: {"email": email_new, "email_verified": True, "name": "Google Swimmer", "picture": pic_url},
    )

    cb_resp = client.get(f"/auth/google/callback?state={state_val}&code=good_code")
    assert cb_resp.status_code == 302
    assert "/auth/google/complete-phone" in cb_resp.headers["Location"]

    phone_page = client.get("/auth/google/complete-phone").get_data(as_text=True)
    assert email_new in phone_page
    assert "d-flex flex-column align-items-center text-center mb-4" in phone_page
    assert "rounded-circle mx-auto d-block mb-3 shadow" in phone_page

    link_resp = client.post(
        "/auth/google/complete-phone",
        data={"name": "Google Swimmer", "phone": new_phone},
        follow_redirects=False,
    )
    assert link_resp.status_code == 302
    acc = account_repo.find_account_by_phone(new_phone)
    assert acc is not None
    assert acc["email"].lower() == email_new
    assert acc["email_verified"] is True
    assert acc["profile_pic_url"] == pic_url

    dash_html = client.get("/").get_data(as_text=True)
    assert pic_url in dash_html

    # 3. Returning Google swimmer (email already stored) logs straight in with 1 click (no phone prompt)
    client.get("/logout")
    auth_start_2 = client.get("/auth/google/login?role=guest")
    state_val_2 = urllib.parse.parse_qs(urllib.parse.urlparse(auth_start_2.headers["Location"]).query)["state"][0]
    cb_resp_2 = client.get(f"/auth/google/callback?state={state_val_2}&code=good_code_2")
    assert cb_resp_2.status_code == 302
    assert "/auth/google/complete-phone" not in cb_resp_2.headers["Location"]
    with client.session_transaction() as sess:
        assert sess["role"] == "guest"
        assert sess["guest_phone"] == new_phone
        assert sess["email_verified"] is True

    # 4. Existing phone-only swimmer links Google email cleanly without duplicating account
    client.get("/logout")
    account_repo.get_or_create_guest_account(existing_phone, "Existing Phone User", email="", mark_login=False)
    auth_start_3 = client.get("/auth/google/login?role=guest")
    state_val_3 = urllib.parse.parse_qs(urllib.parse.urlparse(auth_start_3.headers["Location"]).query)["state"][0]
    monkeypatch.setattr(
        auth_routes,
        "_fetch_google_userinfo",
        lambda tok: {"email": email_existing, "email_verified": True, "name": "Existing User", "picture": ""},
    )
    cb_resp_3 = client.get(f"/auth/google/callback?state={state_val_3}&code=code_3")
    assert "/auth/google/complete-phone" in cb_resp_3.headers["Location"]
    client.post("/auth/google/complete-phone", data={"name": "Existing Phone User", "phone": existing_phone})
    linked_acc = account_repo.find_account_by_phone(existing_phone)
    assert linked_acc["email"].lower() == email_existing
    assert linked_acc["email_verified"] is True


def test_google_oauth_coach_approved_pending_and_unregistered(client, monkeypatch):
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(Config, "GOOGLE_CLIENT_SECRET", "test-client-secret")

    approved_user = f"g_coach_ok_{uuid.uuid4().hex[:5]}"
    pending_user = f"g_coach_pend_{uuid.uuid4().hex[:5]}"
    approved_email = f"{approved_user}@test_stp_v2.local"
    pending_email = f"{pending_user}@test_stp_v2.local"
    unknown_email = f"unknown_{uuid.uuid4().hex[:5]}@test_stp_v2.local"

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO trainers (
                username, password_hash, name, phone, email, residence_location,
                rating, is_approved, is_blocked, is_active, id_number
            ) VALUES
            (%s, %s, 'Approved Google Coach', '9000011111', %s, 'Hyderabad', 5.0, TRUE, FALSE, TRUE, %s),
            (%s, %s, 'Pending Google Coach', '9000022222', %s, 'Hyderabad', 5.0, FALSE, FALSE, TRUE, %s)
            """,
            (
                approved_user, hash_password("Pass@1234"), approved_email, f"STPC{uuid.uuid4().int % 9000 + 1000}",
                pending_user, hash_password("Pass@1234"), pending_email, f"STPC{uuid.uuid4().int % 9000 + 1000}",
            ),
        )
    invalidate_cache("coaches:")

    try:
        monkeypatch.setattr(auth_routes, "_exchange_google_code", lambda code, uri: {"access_token": "tok_coach"})

        # 1. Approved coach logs straight in
        s1 = urllib.parse.parse_qs(urllib.parse.urlparse(client.get("/auth/google/login?role=trainer").headers["Location"]).query)["state"][0]
        monkeypatch.setattr(
            auth_routes,
            "_fetch_google_userinfo",
            lambda tok: {"email": approved_email, "email_verified": True, "name": "Approved Google Coach", "picture": ""},
        )
        r1 = client.get(f"/auth/google/callback?state={s1}&code=c1")
        assert r1.status_code == 302
        with client.session_transaction() as sess:
            assert sess["role"] == "trainer"
            assert sess["trainer_username"] == approved_user
        client.get("/logout")

        # 2. Pending (unapproved) coach cannot log in via Google
        s2 = urllib.parse.parse_qs(urllib.parse.urlparse(client.get("/auth/google/login?role=trainer").headers["Location"]).query)["state"][0]
        monkeypatch.setattr(
            auth_routes,
            "_fetch_google_userinfo",
            lambda tok: {"email": pending_email, "email_verified": True, "name": "Pending Google Coach", "picture": ""},
        )
        r2 = client.get(f"/auth/google/callback?state={s2}&code=c2")
        assert r2.status_code == 302
        assert "role=trainer" in r2.headers["Location"]
        with client.session_transaction() as sess:
            assert "trainer_username" not in sess

        # 3. Unregistered coach email redirected to /register
        s3 = urllib.parse.parse_qs(urllib.parse.urlparse(client.get("/auth/google/login?role=trainer").headers["Location"]).query)["state"][0]
        monkeypatch.setattr(
            auth_routes,
            "_fetch_google_userinfo",
            lambda tok: {"email": unknown_email, "email_verified": True, "name": "Random Coach", "picture": ""},
        )
        r3 = client.get(f"/auth/google/callback?state={s3}&code=c3")
        assert r3.status_code == 302
        assert "/register" in r3.headers["Location"]
    finally:
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM trainer_locations WHERE LOWER(trainer_username) = ANY(%s)", ([approved_user, pending_user],))
            cur.execute("DELETE FROM trainers WHERE LOWER(username) = ANY(%s)", ([approved_user, pending_user],))
        invalidate_cache("coaches:")
