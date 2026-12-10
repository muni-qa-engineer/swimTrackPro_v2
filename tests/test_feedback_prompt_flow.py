"""Unit & integration tests for the RedBus-style post-package feedback bottom overlay."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.db import db_cursor
from core.security import hash_password
from services.dashboard_service import get_pending_feedback_prompt, is_feedback_popup_package
from tests.pages import LoginPage


def _cleanup_test_coaches(*usernames):
    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM coach_feedback WHERE trainer_username = ANY(%s)", (list(usernames),))
        cur.execute("DELETE FROM bookings WHERE trainer_username = ANY(%s)", (list(usernames),))
        cur.execute("DELETE FROM trainers WHERE username = ANY(%s)", (list(usernames),))


def _insert_synthetic_coach(username, name="Feedback Coach"):
    with db_cursor(commit=True) as cur:
        cur.execute(
            """
            INSERT INTO trainers (username, password_hash, name, is_approved, rating)
            VALUES (%s, %s, %s, TRUE, 4.00)
            ON CONFLICT (username) DO UPDATE SET is_approved = TRUE, name = EXCLUDED.name
            """,
            (username, hash_password("TestPass123!"), name),
        )


def test_feedback_popup_package_eligibility_unit():
    assert is_feedback_popup_package("Single") is False
    assert is_feedback_popup_package("single") is False
    assert is_feedback_popup_package("Demo") is False
    assert is_feedback_popup_package("demo") is False
    assert is_feedback_popup_package("") is False
    assert is_feedback_popup_package(None) is False

    assert is_feedback_popup_package("Monthly") is True
    assert is_feedback_popup_package("monthly_2d") is True
    assert is_feedback_popup_package("Custom") is True
    assert is_feedback_popup_package("3_months") is True
    assert is_feedback_popup_package("3 Months") is True
    assert is_feedback_popup_package("6_months") is True
    assert is_feedback_popup_package("9_months") is True
    assert is_feedback_popup_package("12_months") is True
    assert is_feedback_popup_package("1 Year Package") is True


def test_feedback_prompt_selection_rules_unit():
    base_bookings = [
        {
            "id": "b-single",
            "booking_code": "STP-S1",
            "trainer_username": "coach_x",
            "trainer_name": "Coach X",
            "student": "Swimmer 1",
            "package": "Single",
            "start_date": "2026-10-01",
            "end_date": "2026-10-01",
            "is_completed": True,
            "completed_classes": 1,
            "total_classes": 1,
            "feedback_prompt_count": 0,
            "feedback_prompt_cooldown_ok": True,
        },
        {
            "id": "b-custom-old",
            "booking_code": "STP-C1",
            "trainer_username": "coach_no_exist",
            "trainer_name": "Coach Old",
            "student": "Swimmer 1",
            "package": "Custom",
            "start_date": "2026-08-01",
            "end_date": "2026-08-20",
            "is_completed": True,
            "completed_classes": 6,
            "total_classes": 6,
            "feedback_prompt_count": 0,
            "feedback_prompt_cooldown_ok": True,
        },
        {
            "id": "b-3m-new",
            "booking_code": "STP-3M1",
            "trainer_username": "coach_no_exist_2",
            "trainer_name": "Coach New",
            "student": "Swimmer 2",
            "package": "3_months",
            "start_date": "2026-09-01",
            "end_date": "2026-11-30",
            "is_completed": True,
            "completed_classes": 36,
            "total_classes": 36,
            "feedback_prompt_count": 1,
            "feedback_prompt_cooldown_ok": True,
        },
    ]

    # Session guard blocks prompt
    assert get_pending_feedback_prompt(999999, base_bookings, session_obj={"feedback_prompted_this_session": "b-3m-new"}) is None

    # Selects most recently ended eligible package, ignoring Single
    selected = get_pending_feedback_prompt(999999, base_bookings, session_obj={})
    assert selected is not None
    assert selected["booking_id"] == "b-3m-new"
    assert selected["prompt_number"] == 2

    # Cooldown False or count >= 2 skips b-3m-new and falls back to b-custom-old
    base_bookings[2]["feedback_prompt_cooldown_ok"] = False
    selected_fallback = get_pending_feedback_prompt(999999, base_bookings, session_obj={})
    assert selected_fallback is not None
    assert selected_fallback["booking_id"] == "b-custom-old"

    base_bookings[1]["feedback_prompt_count"] = 2
    assert get_pending_feedback_prompt(999999, base_bookings, session_obj={}) is None


def test_feedback_overlay_lifecycle_48h_cooldown_and_dismiss_cap_e2e(client, cleanup_phones):
    coach_user = "test_fb_coach_1"
    test_phone = "9990003344"
    cleanup_phones.append(test_phone)
    _cleanup_test_coaches(coach_user)
    _insert_synthetic_coach(coach_user, "Coach Meera")

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    start_m = today - timedelta(days=35)
    end_m = today - timedelta(days=5)

    try:
        with db_cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
                (test_phone, "Overlay Guest", "STP_TEST_FB1"),
            )
            acc_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
                (acc_id, "Ananya"),
            )
            stu_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO bookings (
                    id, booking_code, account_id, student_id, trainer_username,
                    package, selected_days, location_snapshot, start_date, end_date, session_time,
                    persons, fee, payment_status, lifecycle_status, is_force_completed, force_completed_classes
                ) VALUES
                (%s, 'STP-FB-S1', %s, %s, %s, 'Single', 'Sunday', 'Pool A', %s, %s, '07:00 AM', 1, 750, 'paid', 'completed', TRUE, 1),
                (%s, 'STP-FB-M1', %s, %s, %s, 'Monthly', 'Saturday,Sunday', 'Pool A', %s, %s, '07:00 AM', 1, 5000, 'paid', 'completed', TRUE, 8)
                """,
                (
                    "test-fb-single-1", acc_id, stu_id, coach_user, end_m, end_m,
                    "test-fb-monthly-1", acc_id, stu_id, coach_user, start_m, end_m,
                ),
            )

        # Prompt #1 appears on first visit to guest dashboard
        LoginPage(client).login_guest("Overlay Guest", test_phone)
        html_1 = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' in html_1
        assert 'data-booking-id="test-fb-monthly-1"' in html_1
        assert 'data-booking-id="test-fb-single-1"' not in html_1

        # Same-session guard: navigating back to "/" in the same session does NOT re-show popup
        html_same_session = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' not in html_same_session

        # Dismiss Prompt #1 -> sets count=1 and feedback_prompt_last_at=NOW()
        dismiss_1 = client.post(
            "/api/feedback/dismiss",
            json={"booking_id": "test-fb-monthly-1"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert dismiss_1.status_code == 200
        assert dismiss_1.get_json()["feedback_prompt_count"] == 1

        # New login within 48h window -> still suppressed by cooldown
        client.get("/logout")
        LoginPage(client).login_guest("Overlay Guest", test_phone)
        html_cooldown = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' not in html_cooldown

        # Fast-forward >= 48 hours -> Prompt #2 appears on new session
        with db_cursor(commit=True) as cur:
            cur.execute(
                "UPDATE bookings SET feedback_prompt_last_at = CURRENT_TIMESTAMP - INTERVAL '49 hours' WHERE id = %s",
                ("test-fb-monthly-1",),
            )
        client.get("/logout")
        LoginPage(client).login_guest("Overlay Guest", test_phone)
        html_2 = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' in html_2
        assert 'data-booking-id="test-fb-monthly-1"' in html_2

        # Dismiss Prompt #2 -> count=2, permanent stop even after 72+ hours
        dismiss_2 = client.post(
            "/api/feedback/dismiss",
            json={"booking_id": "test-fb-monthly-1"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert dismiss_2.status_code == 200
        assert dismiss_2.get_json()["feedback_prompt_count"] == 2

        with db_cursor(commit=True) as cur:
            cur.execute(
                "UPDATE bookings SET feedback_prompt_last_at = CURRENT_TIMESTAMP - INTERVAL '72 hours' WHERE id = %s",
                ("test-fb-monthly-1",),
            )
        client.get("/logout")
        LoginPage(client).login_guest("Overlay Guest", test_phone)
        html_stopped = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' not in html_stopped
    finally:
        _cleanup_test_coaches(coach_user)


def test_feedback_overlay_ajax_submit_stops_future_prompts_and_updates_rating(client, cleanup_phones):
    coach_user = "test_fb_coach_2"
    test_phone = "9990003355"
    cleanup_phones.append(test_phone)
    _cleanup_test_coaches(coach_user)
    _insert_synthetic_coach(coach_user, "Coach Kabir")

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    start_c = today - timedelta(days=20)
    end_c = today - timedelta(days=2)

    try:
        with db_cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
                (test_phone, "Custom Guest", "STP_TEST_FB2"),
            )
            acc_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
                (acc_id, "Rohan"),
            )
            stu_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO bookings (
                    id, booking_code, account_id, student_id, trainer_username,
                    package, selected_days, location_snapshot, start_date, end_date, session_time,
                    persons, fee, payment_status, lifecycle_status, is_force_completed, force_completed_classes
                ) VALUES (
                    'test-fb-custom-1', 'STP-FB-C1', %s, %s, %s,
                    'Custom', 'Monday,Wednesday,Friday', 'Pool B', %s, %s, '05:00 PM',
                    1, 4500, 'paid', 'completed', TRUE, 6
                )
                """,
                (acc_id, stu_id, coach_user, start_c, end_c),
            )

        LoginPage(client).login_guest("Custom Guest", test_phone)
        html = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' in html
        assert 'data-booking-id="test-fb-custom-1"' in html

        resp = client.post(
            f"/coach/feedback/{coach_user}",
            json={"rating": 5, "comment": "Excellent custom coaching!", "booking_id": "test-fb-custom-1"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert resp.status_code == 200
        assert resp.get_json()["success"] is True

        with db_cursor() as cur:
            cur.execute(
                "SELECT rating, comment FROM coach_feedback WHERE trainer_username = %s AND account_id = %s",
                (coach_user, acc_id),
            )
            fb_row = cur.fetchone()
            assert fb_row is not None
            assert fb_row[0] == 5
            assert fb_row[1] == "Excellent custom coaching!"

            cur.execute("SELECT rating FROM trainers WHERE username = %s", (coach_user,))
            assert float(cur.fetchone()[0]) == 5.0

            cur.execute("SELECT feedback_prompt_count FROM bookings WHERE id = 'test-fb-custom-1'")
            assert cur.fetchone()[0] == 2

        # Next fresh login must NOT prompt again
        client.get("/logout")
        LoginPage(client).login_guest("Custom Guest", test_phone)
        html_after = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' not in html_after
    finally:
        _cleanup_test_coaches(coach_user)


def test_single_package_never_triggers_overlay_keeps_card_review(client, cleanup_phones):
    coach_user = "test_fb_coach_3"
    test_phone = "9990003366"
    cleanup_phones.append(test_phone)
    _cleanup_test_coaches(coach_user)
    _insert_synthetic_coach(coach_user, "Coach Tara")

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    end_s = today - timedelta(days=1)

    try:
        with db_cursor(commit=True) as cur:
            cur.execute(
                "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
                (test_phone, "Single Guest", "STP_TEST_FB3"),
            )
            acc_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
                (acc_id, "Dev"),
            )
            stu_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO bookings (
                    id, booking_code, account_id, student_id, trainer_username,
                    package, selected_days, location_snapshot, start_date, end_date, session_time,
                    persons, fee, payment_status, lifecycle_status, is_force_completed, force_completed_classes
                ) VALUES (
                    'test-fb-single-only', 'STP-FB-SO1', %s, %s, %s,
                    'Single', 'Monday', 'Pool C', %s, %s, '06:00 AM',
                    1, 750, 'paid', 'completed', TRUE, 1
                )
                """,
                (acc_id, stu_id, coach_user, end_s, end_s),
            )

        LoginPage(client).login_guest("Single Guest", test_phone)
        dash_html = client.get("/").get_data(as_text=True)
        assert 'id="postPackageFeedbackDialog"' not in dash_html

        bookings_html = client.get("/my-bookings").get_data(as_text=True)
        assert f"openReviewModal('{coach_user}'" in bookings_html

        form_resp = client.post(
            f"/coach/feedback/{coach_user}",
            data={"rating": "4", "comment": "Good single class"},
            follow_redirects=False,
        )
        assert form_resp.status_code == 302
    finally:
        _cleanup_test_coaches(coach_user)
