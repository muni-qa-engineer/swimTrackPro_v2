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
