"""Unit & E2E tests for Coach Availability (Active/Inactive) and Single-Active Coaching Locations."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import uuid

from core.cache import invalidate_cache
from core.db import db_cursor
from core.security import hash_password
from repositories import trainer_repo
from tests.config import ADMIN_USERNAME


def _create_synthetic_coach(username, password, residence_location="Andhra Pradesh", is_approved=False, is_active=True):
    trainer_repo.ensure_trainer_availability_schema()
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM trainer_locations WHERE LOWER(trainer_username) = LOWER(%s)", (username,))
        cur.execute("DELETE FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
        cur.execute(
            """
            INSERT INTO trainers (
                username, password_hash, name, phone, email, whatsapp,
                experience, qualification, currently_working, residence_location,
                training_locations, rating, is_approved, is_blocked, is_active, id_number
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                '6 Years', 'ASCA Level 2', 'Aqua Club', %s,
                %s, 4.9, %s, FALSE, %s, %s
            )
            """,
            (
                username,
                hash_password(password),
                f"Coach {username[-4:].upper()}",
                "9000012345",
                f"{username}@test_stp_v2.local",
                "9000012345",
                residence_location,
                residence_location,
                is_approved,
                is_active,
                f"STPT{uuid.uuid4().hex[:4].upper()}",
            ),
        )
        trainer_repo.ensure_trainer_locations_seeded(username, cur=cur)
    invalidate_cache("coaches:")


def _cleanup_coach(username):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE LOWER(trainer_username) = LOWER(%s)", (username,))
        cur.execute("DELETE FROM trainer_locations WHERE LOWER(trainer_username) = LOWER(%s)", (username,))
        cur.execute("DELETE FROM trainers WHERE LOWER(username) = LOWER(%s)", (username,))
    invalidate_cache("coaches:")


def test_coach_registration_approval_seeds_default_active_location(client):
    coach_user = f"coach_loc_{uuid.uuid4().hex[:6]}"
    try:
        _create_synthetic_coach(coach_user, "Pass@1234", residence_location="Vijayawada, Andhra Pradesh", is_approved=False)

        # Unapproved coach cannot log in and is not publicly listed
        login_resp = client.post("/login", data={"role": "trainer", "name": coach_user, "password": "Pass@1234"})
        assert login_resp.status_code == 302
        assert all(c["username"] != coach_user for c in trainer_repo.list_approved_coaches())

        # Admin approves coach -> registered residence location is seeded Active by default
        with client.session_transaction() as sess:
            sess["user_name"] = "Admin"
            sess["role"] = "admin"
            sess["id_number"] = "STPA0001"

        app_resp = client.post(f"/admin/approve_trainer/{coach_user}")
        assert app_resp.status_code == 302

        locs = trainer_repo.get_trainer_locations(coach_user)
        assert len(locs) == 1
        assert locs[0]["location_name"] == "Vijayawada, Andhra Pradesh"
        assert locs[0]["is_active"] is True

        # Visible on landing page with default active location
        with client.session_transaction() as sess:
            sess.clear()
        home_html = client.get("/").get_data(as_text=True)
        assert "Vijayawada, Andhra Pradesh" in home_html
    finally:
        _cleanup_coach(coach_user)


def test_coach_adds_second_location_and_toggles_active_exclusively(client):
    coach_user = f"coach_sw_{uuid.uuid4().hex[:6]}"
    try:
        _create_synthetic_coach(coach_user, "Pass@1234", residence_location="Andhra Pradesh", is_approved=True)

        with client.session_transaction() as sess:
            sess["user_name"] = "Coach Switch"
            sess["role"] = "trainer"
            sess["trainer_username"] = coach_user

        # Add second location -> must default to Inactive while Andhra Pradesh remains Active
        add_resp = client.post("/api/trainer/locations", json={"location_name": "Hyderabad"})
        assert add_resp.status_code == 200
        add_data = add_resp.get_json()
        assert add_data["success"] is True
        locs = add_data["locations"]
        assert len(locs) == 2

        by_name = {l["location_name"]: l for l in locs}
        assert by_name["Andhra Pradesh"]["is_active"] is True
        assert by_name["Hyderabad"]["is_active"] is False

        # Toggle Hyderabad ON -> Hyderabad becomes Active and Andhra Pradesh automatically turns Inactive
        hyd_id = by_name["Hyderabad"]["id"]
        tog_resp = client.post(f"/api/trainer/locations/{hyd_id}/toggle", json={"is_active": True})
        assert tog_resp.status_code == 200
        tog_data = tog_resp.get_json()
        assert tog_data["active_location"] == "Hyderabad"
        after = {l["location_name"]: l for l in tog_data["locations"]}
        assert after["Hyderabad"]["is_active"] is True
        assert after["Andhra Pradesh"]["is_active"] is False

        # Landing page and booking page show Hyderabad as active coaching location
        with client.session_transaction() as sess:
            sess.clear()
        landing_html = client.get("/").get_data(as_text=True)
        assert "Hyderabad" in landing_html

        # Delete inactive Andhra Pradesh location succeeds cleanly
        with client.session_transaction() as sess:
            sess["user_name"] = "Coach Switch"
            sess["role"] = "trainer"
            sess["trainer_username"] = coach_user
        del_resp = client.delete(f"/api/trainer/locations/{after['Andhra Pradesh']['id']}")
        assert del_resp.status_code == 200
        assert len(del_resp.get_json()["locations"]) == 1
    finally:
        _cleanup_coach(coach_user)


def test_active_coach_requires_at_least_one_active_location(client):
    coach_user = f"coach_req4_{uuid.uuid4().hex[:6]}"
    try:
        _create_synthetic_coach(coach_user, "Pass@1234", residence_location="Andhra Pradesh", is_approved=True)
        locs = trainer_repo.get_trainer_locations(coach_user)
        loc_id = locs[0]["id"]

        with client.session_transaction() as sess:
            sess["user_name"] = "Coach Req4"
            sess["role"] = "trainer"
            sess["trainer_username"] = coach_user

        # Cannot deactivate or delete the only active location while Coach is Active
        bad_tog = client.post(f"/api/trainer/locations/{loc_id}/toggle", json={"is_active": False})
        assert bad_tog.status_code == 400
        assert "at least one coaching location" in bad_tog.get_json()["error"].lower()

        bad_del = client.delete(f"/api/trainer/locations/{loc_id}")
        assert bad_del.status_code == 400

        # Coach turns availability Inactive -> now deactivating location is permitted
        off_resp = client.post("/api/trainer/availability", json={"is_active": False})
        assert off_resp.status_code == 200
        assert off_resp.get_json()["is_active"] is False

        loc_off = client.post(f"/api/trainer/locations/{loc_id}/toggle", json={"is_active": False})
        assert loc_off.status_code == 200

        # While 0 locations are active, Coach CANNOT set availability back to Active
        bad_act = client.post("/api/trainer/availability", json={"is_active": True})
        assert bad_act.status_code == 400
        assert "at least one coaching location" in bad_act.get_json()["error"].lower()

        # Also blocked on /profile form submit if 0 active locations exist
        prof_resp = client.post(
            "/profile",
            data={
                "name": "Coach Req4",
                "phone": "9000012345",
                "whatsapp": "9000012345",
                "email": f"{coach_user}@test_stp_v2.local",
                "experience": "6 Years",
                "qualification": "ASCA Level 2",
                "currently_working": "Aqua Club",
                "residence_location": "Andhra Pradesh",
                "availability_form_present": "1",
                "is_active": "true",
            },
            follow_redirects=False,
        )
        assert prof_resp.status_code == 302
        assert trainer_repo.get_trainer_by_username(coach_user)["is_active"] is False

        # Re-activate location -> now Coach can turn Active
        assert client.post(f"/api/trainer/locations/{loc_id}/toggle", json={"is_active": True}).status_code == 200
        good_act = client.post("/api/trainer/availability", json={"is_active": True})
        assert good_act.status_code == 200
        assert good_act.get_json()["is_active"] is True
    finally:
        _cleanup_coach(coach_user)


def test_public_profile_visibility_section_and_admin_control_and_booking_guard(client, cleanup_phones):
    coach_user = f"coach_vis_{uuid.uuid4().hex[:6]}"
    swimmer_phone = f"91{uuid.uuid4().int % 10**8:08d}"
    cleanup_phones.append(swimmer_phone)
    tomorrow = (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)).strftime("%Y-%m-%d")
    try:
        _create_synthetic_coach(coach_user, "Pass@1234", residence_location="Gachibowli, Hyderabad", is_approved=True)

        # 1. Coach logs in and views Profile -> Section 06 Public Profile & Visibility + Section 04 Locations
        assert client.post("/login", data={"role": "trainer", "name": coach_user, "password": "Pass@1234"}).status_code == 302
        profile_html = client.get("/profile").get_data(as_text=True)
        assert "Public Profile & Visibility" in profile_html
        assert "Coach Availability Status" in profile_html
        assert "Coaching Locations" in profile_html
        assert "Gachibowli, Hyderabad" in profile_html

        # 2. Coach sets status Inactive via Profile Public Profile & Visibility form (unchecked is_active)
        save_resp = client.post(
            "/profile",
            data={
                "phone": "9000012345",
                "whatsapp": "9000012345",
                "email": f"{coach_user}@test_stp_v2.local",
                "experience": "6 Years",
                "qualification": "ASCA Level 2",
                "currently_working": "Aqua Club",
                "residence_location": "Gachibowli, Hyderabad",
                "availability_form_present": "1",
                "public_profile_visible": "true",
            },
            follow_redirects=False,
        )
        assert save_resp.status_code == 302
        assert trainer_repo.get_trainer_by_username(coach_user)["is_active"] is False

        # Coach dashboard still accessible to Inactive coach and displays Inactive status
        dash_html = client.get("/").get_data(as_text=True)
        assert "Inactive" in dash_html
        assert "Gachibowli, Hyderabad" in dash_html

        # Swimmer cannot see Inactive coach on landing/booking, and POST /book rejects inactive coach
        with client.session_transaction() as sess:
            sess.clear()
        assert all(c["username"] != coach_user for c in trainer_repo.list_approved_coaches())

        client.post("/login", data={"role": "guest", "name": "Test Swimmer", "phone": swimmer_phone})
        booking_html = client.get("/booking").get_data(as_text=True)
        assert f'value="{coach_user}"' not in booking_html

        book_fail = client.post(
            "/book",
            data={
                "student": "Test Swimmer",
                "phone": swimmer_phone,
                "trainer_username": coach_user,
                "package": "Single",
                "date": tomorrow,
                "time": "07:00 AM",
                "location": "My Pool",
                "persons": "1",
                "consent_accepted": "true",
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert book_fail.status_code == 400
        assert "inactive" in book_fail.get_json()["error"].lower()

        # 3. Admin toggles coach Active from Admin Dashboard -> coach becomes available again
        with client.session_transaction() as sess:
            sess.clear()
            sess["user_name"] = "Admin"
            sess["role"] = "admin"
            sess["id_number"] = "STPA0001"
            sess["admin_username"] = ADMIN_USERNAME

        admin_html = client.get("/?section=coaches").get_data(as_text=True)
        assert f"/admin/toggle_trainer_availability/{coach_user}" in admin_html

        adm_on = client.post(
            f"/admin/toggle_trainer_availability/{coach_user}",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert adm_on.status_code == 200
        assert adm_on.get_json()["is_active"] is True
        assert any(c["username"] == coach_user for c in trainer_repo.list_approved_coaches())

        # Admin can also set coach Inactive via scoped API (used in Admin Profile Override)
        adm_off = client.post(
            "/api/trainer/availability",
            json={"trainer_username": coach_user, "is_active": False},
        )
        assert adm_off.status_code == 200
        assert adm_off.get_json()["is_active"] is False
    finally:
        _cleanup_coach(coach_user)
