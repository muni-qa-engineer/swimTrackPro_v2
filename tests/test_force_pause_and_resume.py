"""Unit & integration tests for Coach Force Pause, Auto-Resume, End Date shifting, and Early Resume."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.db import db_cursor
from repositories import booking_repo
from services.dashboard_service import get_trainer_dashboard_data
from swimtrackpro.routes.bookings import shift_end_date
from tests.config import SAMPLE_COACH_USERNAME


def test_shift_end_date_unit():
    assert shift_end_date("2027-01-01", 7, "2027-01-01") == "2027-01-08"
    assert shift_end_date("2027-01-01", 3, "2027-01-01") == "2027-01-04"
    assert shift_end_date("2027-01-01", 0, "2027-01-01") == "2027-01-01"


def test_coach_force_pause_auto_resume_keeps_exact_progress_and_shifts_end_date(client, cleanup_phones):
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    today_dt = ist_now.date()
    today_str = today_dt.strftime("%Y-%m-%d")

    test_phone = "9990006611"
    cleanup_phones.append(test_phone)
    bid = "test-fp-auto-001"

    # Build a 9-class Monthly booking (3 dates before today, 6 future dates) where only 2 classes were done
    past_3 = [
        (today_dt - timedelta(days=6)).strftime("%Y-%m-%d"),
        (today_dt - timedelta(days=4)).strftime("%Y-%m-%d"),
        (today_dt - timedelta(days=2)).strftime("%Y-%m-%d"),
    ]
    future_6 = [
        (today_dt + timedelta(days=1 + i * 2)).strftime("%Y-%m-%d")
        for i in range(6)
    ]
    initial_cal = ",".join(past_3 + future_6)
    base_start = today_dt - timedelta(days=7)
    base_end = today_dt + timedelta(days=23)
    attended_2 = f"{past_3[0]},{past_3[1]}"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Pause Owner", "STP_TEST_FP1"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Freeze Aarav"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status, attended_sessions, calendar_dates_override
            ) VALUES (
                %s, 'STP-FP-1', %s, %s, %s,
                'Monthly', 'Monday,Wednesday,Friday', 'Test Pool, Hyderabad', %s, %s, '07:00 AM',
                1, 5000, 'not_paid', 'active', %s, %s
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, base_start, base_end, attended_2, initial_cal),
        )

    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    pause_resp = client.post(
        f"/booking/force_pause/{bid}",
        json={"classes_done": 2, "pause_days": 7, "amount_collected": 5000, "notes": "Pool maintenance"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert pause_resp.status_code == 200
    assert pause_resp.get_json()["success"] is True

    b_paused = booking_repo.get_booking_by_id(bid)
    assert b_paused["lifecycle_status"] == "paused"
    assert b_paused["original_end_date"] == base_end.strftime("%Y-%m-%d")
    assert b_paused["end_date"] >= (base_end + timedelta(days=7)).strftime("%Y-%m-%d")
    assert b_paused["auto_resume_date"] == (today_dt + timedelta(days=7)).strftime("%Y-%m-%d")
    assert b_paused["completed_classes"] == 2
    assert b_paused["remaining_classes"] == 7
    assert b_paused["total_classes"] == 9
    # Must NOT falsely flip an unpaid booking to paid
    assert b_paused["payment_status"] == "not_paid"

    # Simulate auto-resume arriving today where a rescheduled session lands on today_str
    # (and test past auto-resume boundary without falsely jumping to 5/9!)
    if ist_now.hour >= 2:
        past_time = (ist_now - timedelta(hours=2)).strftime("%I:00 %p")
        past_cal = f"{past_3[0]},{past_3[1]},{today_str}," + ",".join(
            (today_dt + timedelta(days=2 + i * 2)).strftime("%Y-%m-%d") for i in range(6)
        )
        with db_cursor(commit=True) as cur:
            cur.execute(
                """
                UPDATE bookings
                SET pause_start_date = %s,
                    auto_resume_date = %s,
                    session_time = %s,
                    calendar_dates_override = %s
                WHERE id = %s
                """,
                (today_dt - timedelta(days=7), today_dt, past_time, past_cal, bid),
            )

        resumed_cnt = booking_repo.auto_resume_expired_pauses(cooldown_seconds=0)
        assert resumed_cnt >= 1

        b_resumed = booking_repo.get_booking_by_id(bid)
        assert b_resumed["lifecycle_status"] == "active"
        assert b_resumed["used_pause_days"] == 7
        assert b_resumed["remaining_classes_at_pause"] is None
        # Critical assertion: stays strictly at 2/9 after auto-resume until coach marks attendance!
        assert b_resumed["completed_classes"] == 2
        assert b_resumed["total_classes"] == 9

        coach_ctx = get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)
        assert any(str(p["booking_id"]) == bid for p in coach_ctx["pending_confirmations"])

        conf_resp = client.post(
            "/api/coach/confirm_session",
            json={"booking_id": bid, "session_date": today_str, "status": "completed"},
        )
        assert conf_resp.status_code == 200
        b_after_att = booking_repo.get_booking_by_id(bid)
        assert b_after_att["completed_classes"] == 3
        assert b_after_att["total_classes"] == 9


def test_coach_early_resume_all_packages_monthly_and_quarterly(client, cleanup_phones):
    today_dt = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    test_phone = "9990006622"
    cleanup_phones.append(test_phone)

    bid_m = "test-fp-early-m"
    bid_q = "test-fp-early-q"
    m_start = today_dt - timedelta(days=8)
    m_end = m_start + timedelta(days=30)
    q_start = today_dt - timedelta(days=10)
    q_end = q_start + timedelta(days=90)

    past_dates = [
        (today_dt - timedelta(days=5)).strftime("%Y-%m-%d"),
        (today_dt - timedelta(days=3)).strftime("%Y-%m-%d"),
    ]
    future_dates = [(today_dt + timedelta(days=2 + i * 3)).strftime("%Y-%m-%d") for i in range(7)]

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = ANY(%s)", ([bid_m, bid_q],))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Early Resume Owner", "STP_TEST_FP2"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Resume Riya"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status, attended_sessions, calendar_dates_override, allocated_pause_days
            ) VALUES
            (%s, 'STP-ER-M', %s, %s, %s, 'Monthly', 'Mon,Wed,Fri', 'Pool X', %s, %s, '06:00 PM', 1, 5000, 'paid', 'active', %s, %s, 0),
            (%s, 'STP-ER-Q', %s, %s, %s, '3_months', 'Mon,Wed,Fri', 'Pool X', %s, %s, '06:00 PM', 1, 18000, 'paid', 'active', %s, %s, 15)
            """,
            (
                bid_m, acc_id, stu_id, SAMPLE_COACH_USERNAME, m_start, m_end, ",".join(past_dates), ",".join(past_dates + future_dates),
                bid_q, acc_id, stu_id, SAMPLE_COACH_USERNAME, q_start, q_end, ",".join(past_dates), ",".join(past_dates + future_dates),
            ),
        )

    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    for bid in (bid_m, bid_q):
        r = client.post(
            f"/booking/force_pause/{bid}",
            json={"classes_done": 2, "pause_days": 14, "amount_collected": 0, "notes": "Maintenance"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        assert r.status_code == 200

    # Coach sees Resume Package button on /my-bookings for BOTH Monthly and Quarterly (3_months)!
    my_html = client.get("/my-bookings").get_data(as_text=True)
    assert f"showResumeModal('{bid_m}')" in my_html
    assert f"showResumeModal('{bid_q}')" in my_html

    # Backdate pause_start_date by 3 days, then Coach resumes early
    with db_cursor(commit=True) as cur:
        cur.execute(
            "UPDATE bookings SET pause_start_date = %s WHERE id = ANY(%s)",
            (today_dt - timedelta(days=3), [bid_m, bid_q]),
        )

    for bid, orig_end in ((bid_m, m_end), (bid_q, q_end)):
        res = client.post("/booking/resume", json={"booking_id": bid})
        assert res.status_code == 200
        assert res.get_json()["success"] is True

        b_after = booking_repo.get_booking_by_id(bid)
        assert b_after["lifecycle_status"] == "active"
        assert b_after["used_pause_days"] == 3
        assert b_after["completed_classes"] == 2
        assert b_after["total_classes"] == 9
        # End date reflects actual 3 paused days instead of full 14 paused days
        expected_min_end = (orig_end + timedelta(days=3)).strftime("%Y-%m-%d")
        assert b_after["end_date"] >= expected_min_end
        if bid == bid_m:
            assert b_after["end_date"] < (orig_end + timedelta(days=14)).strftime("%Y-%m-%d")
