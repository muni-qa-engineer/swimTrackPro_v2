"""Unit & end-to-end integration tests for skipped/missed sessions and make-up redemption."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.db import db_cursor
from repositories import booking_repo
from services.dashboard_service import get_guest_dashboard_data, get_trainer_dashboard_data
from tests.config import SAMPLE_COACH_USERNAME
from tests.pages import LoginPage


def _pick_free_weekday_in_range(start_dt, end_dt, blocked_dates):
    cur_dt = start_dt
    while cur_dt <= end_dt:
        d_str = cur_dt.strftime("%Y-%m-%d")
        if d_str not in blocked_dates:
            return d_str
        cur_dt += timedelta(days=1)
    return None


def test_user_skip_redeem_coach_approve_and_progress_e2e(client, cleanup_phones):
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    ist_today = ist_now.date()

    # Schedule a Monthly Sat,Sun booking starting tomorrow with 4 weeks duration
    start_dt = ist_today + timedelta(days=1)
    end_dt = start_dt + timedelta(days=27)
    test_phone = "9990001122"
    cleanup_phones.append(test_phone)
    bid = "test-skip-redeem-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "SkipSwimmer Owner", "STP_TEST_MK1"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Makeup Aarav"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status
            ) VALUES (
                %s, 'STP-MK-1', %s, %s, %s,
                'Monthly', 'Saturday,Sunday', 'Makeup Pool, Hyderabad', %s, %s, '06:00 PM',
                1, 5000, 'paid', 'active'
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, start_dt, end_dt),
        )

    b0 = booking_repo.get_booking_by_id(bid)
    assert len(b0["calendar_dates"]) >= 4
    skip_date = b0["calendar_dates"][1]  # strictly > 24h in future
    other_scheduled_date = b0["calendar_dates"][2]
    assert b0["skip_remaining"] == 3
    assert b0["skip_eligible"] is True
    assert b0["valid_until"] == end_dt.strftime("%Y-%m-%d")
    assert b0["has_available_makeup_credit"] is False

    # 1. Guest skips a session
    LoginPage(client).login_guest("SkipSwimmer Owner", test_phone)
    skip_res = client.post(f"/skip_session/{bid}/{skip_date}", follow_redirects=False)
    assert skip_res.status_code == 302

    b_after_skip = booking_repo.get_booking_by_id(bid)
    assert b_after_skip["skip_remaining"] == 2
    assert b_after_skip["has_available_makeup_credit"] is True
    assert b_after_skip["available_makeup_credit_id"]
    credit_id = b_after_skip["available_makeup_credit_id"]

    # Dashboard & /makeup_request/<bid> reflect credit and direct Redeem link
    dash_html = client.get("/").get_data(as_text=True)
    assert f"/makeup_request/{bid}" in dash_html
    assert "Redeem" in dash_html
    assert f"(Valid until {b_after_skip['valid_until']})" in dash_html

    req_form = client.get(f"/makeup_request/{bid}?credit_id={credit_id}")
    assert req_form.status_code == 200
    assert skip_date in req_form.get_data(as_text=True)

    # 2. Invalid replacement date (same date or existing class) is rejected cleanly
    bad_same = client.post(
        "/submit_makeup_request",
        data={"booking_id": bid, "credit_id": credit_id, "requested_date": skip_date},
        follow_redirects=False,
    )
    assert bad_same.status_code == 302
    assert not booking_repo.get_booking_by_id(bid)["pending_request_id"]

    bad_conflict = client.post(
        "/submit_makeup_request",
        data={"booking_id": bid, "credit_id": credit_id, "requested_date": other_scheduled_date},
        follow_redirects=False,
    )
    assert bad_conflict.status_code == 302
    assert not booking_repo.get_booking_by_id(bid)["pending_request_id"]

    # 3. Valid replacement date within package end_date succeeds
    skip_dt = datetime.strptime(skip_date, "%Y-%m-%d").date()
    repl_date = _pick_free_weekday_in_range(skip_dt + timedelta(days=1), end_dt, set(b_after_skip["calendar_dates"]))
    assert repl_date is not None

    ok_sub = client.post(
        "/submit_makeup_request",
        data={"booking_id": bid, "credit_id": credit_id, "requested_date": repl_date},
        follow_redirects=False,
    )
    assert ok_sub.status_code == 302

    b_pending = booking_repo.get_booking_by_id(bid)
    assert b_pending["pending_request_id"]
    assert b_pending["has_available_makeup_credit"] is False  # Already locked in pending request
    req_id = b_pending["pending_request_id"]
    LoginPage(client).logout()

    # 4. Coach sees Make-up Request in Approvals Needed & approves it
    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    coach_ctx = get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)
    assert any(str(m["id"]) == str(req_id) for m in coach_ctx["pending_makeups"])
    coach_html = client.get("/").get_data(as_text=True)
    assert "Make-up Request" in coach_html
    assert "Approve Make-up" in coach_html

    app_res = client.post(f"/approve_makeup_request/{req_id}", follow_redirects=False)
    assert app_res.status_code == 302

    # 5. Approved replacement date now appears in booking schedule while end_date & total_classes hold steady
    b_approved = booking_repo.get_booking_by_id(bid)
    assert b_approved["pending_request_id"] == ""
    assert b_approved["makeup_used"] is True
    assert repl_date in b_approved["calendar_dates"]
    assert repl_date in b_approved["used_makeup_dates"]
    assert b_approved["total_classes"] == len(b0["calendar_dates"])
    assert b_approved["end_date"] == end_dt.strftime("%Y-%m-%d")

    guest_ctx = get_guest_dashboard_data("SkipSwimmer Owner", test_phone)
    future_raw_dates = {s["raw_date"] for s in guest_ctx["guest_all_future"]}
    assert repl_date in future_raw_dates
    assert skip_date not in future_raw_dates


def test_coach_missed_credit_creation_and_undo_skip_flow(client, cleanup_phones):
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    if ist_now.hour < 2:
        return

    today_str = ist_now.strftime("%Y-%m-%d")
    day_abbr = ist_now.strftime("%A")
    past_start_time = (ist_now - timedelta(hours=2)).strftime("%I:00 %p")
    end_dt = ist_now.date() + timedelta(days=20)

    test_phone = "9990002233"
    cleanup_phones.append(test_phone)
    bid = "test-coach-missed-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "CoachMiss Owner", "STP_TEST_MK2"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Missed Swimmer"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status
            ) VALUES (
                %s, 'STP-MK-2', %s, %s, %s,
                'Monthly', %s, 'Missed Pool, Hyderabad', %s, %s, %s,
                1, 5000, 'paid', 'active'
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, f"{day_abbr},Wednesday", ist_now.date(), end_dt, past_start_time),
        )

    # 1. Coach marks today's completed-window class as Missed -> awards 1 make-up credit
    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    miss_res = client.post(
        "/api/coach/confirm_session",
        json={"booking_id": bid, "session_date": today_str, "status": "missed"},
    )
    assert miss_res.status_code == 200
    assert miss_res.get_json()["success"] is True

    b_missed = booking_repo.get_booking_by_id(bid)
    assert b_missed["has_available_makeup_credit"] is True
    assert today_str in b_missed["skipped_dates"]
    credit_id = b_missed["available_makeup_credit_id"]

    # Swimmer can immediately avail the coach-awarded missed class credit
    LoginPage(client).login_guest("CoachMiss Owner", test_phone)
    repl_date = _pick_free_weekday_in_range(ist_now.date() + timedelta(days=1), end_dt, set(b_missed["calendar_dates"]))
    assert repl_date is not None

    sub_res = client.post(
        "/submit_makeup_request",
        data={"booking_id": bid, "credit_id": credit_id, "requested_date": repl_date},
        follow_redirects=False,
    )
    assert sub_res.status_code == 302
    b_req = booking_repo.get_booking_by_id(bid)
    assert b_req["pending_request_id"]

    # Revoking pending request restores credit, and undoing the credit clears it cleanly
    req_id = b_req["pending_request_id"]
    rev_res = client.post(f"/reject_makeup_request/{req_id}", follow_redirects=False)
    assert rev_res.status_code == 302
    assert booking_repo.get_booking_by_id(bid)["has_available_makeup_credit"] is True

    undo_res = client.post(f"/undo_skip_session/{bid}/{today_str}", follow_redirects=False)
    assert undo_res.status_code == 302
    assert booking_repo.get_booking_by_id(bid)["has_available_makeup_credit"] is False
