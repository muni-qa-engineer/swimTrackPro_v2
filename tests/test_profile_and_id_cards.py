"""POM Tests: Swimmer/Trainer Profile, Blank-by-Default Email Verification, ID Cards, and Client Locations."""

from core.db import db_cursor
from tests.config import ADMIN_PASSWORD, ADMIN_USERNAME, SAMPLE_COACH_USERNAME
from tests.pages import LoginPage, ProfilePage


def test_guest_missing_email_stays_empty_and_verifies_on_profile_save(client, cleanup_phones):
    test_phone = "9990004455"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    profile = ProfilePage(client)

    login.login_guest("Email Check Swimmer", test_phone)
    resp = profile.open()
    assert resp.status_code == 200
    html = profile.html(resp)

    # Critical regression assertion: NEVER autofill devansh@example.com or mark missing email verified!
    assert "devansh@example.com" not in html
    assert "Not Verified" in html or "not verified" in html.lower()

    # Save valid email in profile -> marks email verified and persists preferred doorstep location
    save_resp = profile.update_guest(
        name="Email Check Swimmer",
        email="test_stp_v2_verified@example.com",
        city="Hyderabad",
        state="Telangana",
        preferred_location="My Home Avatar Pool, Puppalguda",
        skill_level="Beginner",
    )
    assert save_resp.status_code == 302

    with db_cursor() as cur:
        cur.execute("SELECT email, email_verified FROM accounts WHERE phone = %s", (test_phone,))
        row = cur.fetchone()
        assert row == ("test_stp_v2_verified@example.com", True)

    after_html = profile.html(profile.open())
    assert "test_stp_v2_verified@example.com" in after_html
    assert "Gachibowli Stadium Pool" not in after_html


def test_doorstep_client_locations_crud(client, cleanup_phones):
    test_phone = "9990005566"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    profile = ProfilePage(client)
    login.login_guest("Location Saver", test_phone)

    created = profile.save_location("Prestige High Fields Pool, Financial District", label="Society Pool")
    assert created.status_code == 201
    loc_id = created.get_json()["data"]["id"]

    listed = profile.list_locations()
    assert listed.status_code == 200
    assert any("Prestige High Fields" in loc["address"] for loc in listed.get_json()["data"])

    deleted = profile.delete_location(loc_id)
    assert deleted.status_code == 200


def test_id_card_and_verify_credential_all_roles(client, cleanup_phones):
    test_phone = "9990006677"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    profile = ProfilePage(client)

    # Guest ID Card + public /verify_id
    login.login_guest("Card Tester", test_phone)
    card_resp = profile.get_id_card()
    assert card_resp.status_code == 200
    card = card_resp.get_json()
    assert card["id_number"].startswith("STPS")
    assert "Home" in card["facility"] or "Pool" in card["facility"]

    verify_resp = client.get(f"/verify_id/{card['id_number']}")
    assert verify_resp.status_code == 200
    assert "Card Tester" in verify_resp.get_data(as_text=True)
    login.logout()

    # Trainer ID Card
    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME
    t_card = profile.get_id_card()
    assert t_card.status_code == 200
    assert t_card.get_json()["role_type"] == "COACH"
    login.logout()

    # Admin ID Card
    login.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    a_card = profile.get_id_card()
    assert a_card.status_code == 200
    assert a_card.get_json()["role_type"] == "SUPER ADMIN"


def test_profile_picture_upload_syncs_across_website(client, monkeypatch, cleanup_phones):
    import io
    import uuid
    from core.cache import invalidate_cache
    from core.db import db_cursor
    from core.security import hash_password
    import swimtrackpro.routes.general as general_routes

    coach_user = f"pic_coach_{uuid.uuid4().hex[:6]}"
    coach_id = f"STPC{uuid.uuid4().int % 9000 + 1000}"
    swimmer_phone = f"91{uuid.uuid4().int % 10**8:08d}"
    cleanup_phones.append(swimmer_phone)

    fake_coach_pic = f"https://res.cloudinary.com/demo/image/upload/v1/{coach_user}.png"
    fake_swimmer_pic = f"https://res.cloudinary.com/demo/image/upload/v1/{swimmer_phone}.png"

    monkeypatch.setattr(general_routes, "upload_image", lambda f, folder="": fake_swimmer_pic if "guest" in folder else fake_coach_pic)
    monkeypatch.setattr(general_routes, "delete_image", lambda url: True)

    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO trainers (
                username, password_hash, name, phone, email, residence_location,
                rating, is_approved, is_blocked, is_active, id_number
            ) VALUES (
                %s, %s, 'Photo Coach', '9000099999', %s, 'Hyderabad',
                5.0, TRUE, FALSE, TRUE, %s
            )
            """,
            (coach_user, hash_password("Pass@1234"), f"{coach_user}@test_stp_v2.local", coach_id),
        )
    invalidate_cache("coaches:")

    try:
        # 1. Swimmer uploads profile picture -> reflected across dashboard, bookings navbar, profile, and ID card
        login = LoginPage(client)
        login.login_guest("Photo Swimmer", swimmer_phone)
        up_sw = client.post(
            "/api/upload_id_card_photo",
            data={"profile_pic": (io.BytesIO(b"fake-png"), "avatar.png")},
            content_type="multipart/form-data",
        )
        assert up_sw.status_code == 200
        assert up_sw.get_json()["photo"] == fake_swimmer_pic

        for route in ("/", "/my-bookings", "/profile"):
            html = client.get(route).get_data(as_text=True)
            assert fake_swimmer_pic in html
        assert client.get("/api/my_id_card").get_json()["photo"] == fake_swimmer_pic
        login.logout()

        # 2. Coach uploads profile picture -> reflected across coach dashboard, profile, about-trainer, public landing, and admin dashboard
        assert client.post("/login", data={"role": "trainer", "name": coach_user, "password": "Pass@1234"}).status_code == 302
        up_co = client.post(
            "/api/upload_id_card_photo",
            data={"profile_pic": (io.BytesIO(b"fake-png"), "coach.png")},
            content_type="multipart/form-data",
        )
        assert up_co.status_code == 200
        assert up_co.get_json()["photo"] == fake_coach_pic

        for route in ("/", "/profile", "/about-trainer"):
            assert fake_coach_pic in client.get(route).get_data(as_text=True)
        login.logout()

        # Public landing page shows coach's newly uploaded photo immediately
        landing_html = client.get("/").get_data(as_text=True)
        assert fake_coach_pic in landing_html

        # 3. Admin overrides coach photo via target_id_number without overwriting Admin's own avatar
        login.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
        admin_dash_html = client.get("/?section=coaches").get_data(as_text=True)
        assert fake_coach_pic in admin_dash_html

        # Remove coach photo via admin target_id_number -> clears coach photo cleanly
        rem_co = client.post("/api/remove_id_card_photo", json={"target_id_number": coach_id})
        assert rem_co.status_code == 200
        assert fake_coach_pic not in client.get("/?section=coaches").get_data(as_text=True)
    finally:
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM trainer_locations WHERE LOWER(trainer_username) = LOWER(%s)", (coach_user,))
            cur.execute("DELETE FROM trainers WHERE LOWER(username) = LOWER(%s)", (coach_user,))
        invalidate_cache("coaches:")
