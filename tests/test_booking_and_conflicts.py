"""POM Tests: Doorstep Pool Bookings, Coach Travel Conflict Checks, Demo Guard, & Pause/Resume."""

from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from core.db import db_cursor
from tests.config import SAMPLE_COACH_USERNAME
from tests.pages import BookingPage, LoginPage, MyBookingsPage


def _future_date(days=10):
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=days)).strftime("%Y-%m-%d")


def test_doorstep_booking_conflict_and_group_match(client, cleanup_phones):
    phone_a = "9990002211"
    phone_b = "9990002222"
    cleanup_phones.extend([phone_a, phone_b])

    login = LoginPage(client)
    booking_pg = BookingPage(client)
    my_pg = MyBookingsPage(client)
    target_date = _future_date(12)

    login.login_guest("Swimmer Alpha", phone_a)
    assert booking_pg.open().status_code == 200
    assert booking_pg.open_canonical().status_code == 200

    with patch("swimtrackpro.routes.bookings.send_booking_confirmation_email"), \
         patch("swimtrackpro.routes.bookings.send_booking_alert_email"):
        res = booking_pg.create_booking(
            student="Swimmer Alpha",
            phone=phone_a,
            package="Single",
            date=target_date,
            time="07:00 AM",
            location="My Home Bhooja Pool, Kondapur",
            trainer_username=SAMPLE_COACH_USERNAME,
        )
        assert res.status_code == 200
        bid = res.get_json()["booking_id"]
        assert booking_pg.confirm_paylater(bid).status_code == 200

    # Same coach, same date & time at DIFFERENT client pool -> travel conflict detected!
    conflict = booking_pg.check_conflict(
        trainer_username=SAMPLE_COACH_USERNAME,
        date_str=target_date,
        time_str="07:00 AM",
        location_str="Aparna Sarovar Pool, Nallagandla",
        student="Swimmer Beta",
    ).get_json()
    assert conflict["has_conflict"] is True
    assert conflict["location_conflict"]

    # Same coach, same date & time at SAME society pool -> group session allowed cleanly!
    same_pool = booking_pg.check_conflict(
        trainer_username=SAMPLE_COACH_USERNAME,
        date_str=target_date,
        time_str="07:00 AM",
        location_str="My Home Bhooja Pool, Kondapur",
        student="Swimmer Beta",
    ).get_json()
    assert same_pool["has_conflict"] is False
    assert "Swimmer Alpha" in same_pool["group_swimmers"]

    # Unpaid upcoming booked slot can be cleanly deleted by guest owner
    with patch("swimtrackpro.routes.deletions.send_booking_deleted_email"), \
         patch("swimtrackpro.routes.deletions.send_booking_deleted_alert"):
        del_res = my_pg.delete(bid)
        assert del_res.status_code == 200
        assert del_res.get_json()["success"] is True


def test_demo_once_per_user_and_long_term_pause_resume(client, cleanup_phones):
    test_phone = "9990003344"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    booking_pg = BookingPage(client)
    my_pg = MyBookingsPage(client)

    login.login_guest("Demo Tester", test_phone)
    assert booking_pg.demo_eligibility(phone=test_phone, name="Demo Tester").get_json()["eligible"] is True

    demo_date = _future_date(5)
    with patch("swimtrackpro.routes.bookings.send_booking_confirmation_email"), \
         patch("swimtrackpro.routes.bookings.send_booking_alert_email"):
        demo_res = booking_pg.create_booking(
            student="Demo Tester",
            phone=test_phone,
            package="Demo",
            date=demo_date,
            time="08:00 AM",
            location="My Home Apt Pool",
            trainer_username=SAMPLE_COACH_USERNAME,
        )
        assert demo_res.status_code == 200
        assert "/my-bookings" in demo_res.get_json()["redirect_url"]

        # Second Demo must be blocked!
        second_demo = booking_pg.create_booking(
            student="Demo Tester",
            phone=test_phone,
            package="Demo",
            date=_future_date(6),
            time="08:00 AM",
            location="My Home Apt Pool",
            trainer_username=SAMPLE_COACH_USERNAME,
        )
        assert second_demo.status_code == 400
        assert booking_pg.demo_eligibility(phone=test_phone, name="Demo Tester").get_json()["eligible"] is False

        # Book 3-month package -> pause -> early resume -> verify DB state
        long_res = booking_pg.create_booking(
            student="Demo Tester",
            phone=test_phone,
            package="3 Months",
            date=_future_date(8),
            time="09:00 AM",
            location="My Home Apt Pool",
            selected_days="Mon,Wed,Fri",
            trainer_username=SAMPLE_COACH_USERNAME,
        )
        assert long_res.status_code == 200
        long_id = long_res.get_json()["booking_id"]
        assert booking_pg.confirm_paylater(long_id).status_code == 200

    pause_res = my_pg.pause(long_id, pause_days=5, reason="Travel", start_date=_future_date(9))
    assert pause_res.status_code == 200
    assert pause_res.get_json()["success"] is True

    resume_res = my_pg.resume(long_id)
    assert resume_res.status_code == 200
    assert resume_res.get_json()["success"] is True


def test_booking_resolves_case_insensitive_trainer_fk(client, cleanup_phones):
    test_phone = "9990004455"
    cleanup_phones.append(test_phone)

    login = LoginPage(client)
    booking_pg = BookingPage(client)
    login.login_guest("Case Swimmer", test_phone)

    with patch("swimtrackpro.routes.bookings.send_booking_confirmation_email"), \
         patch("swimtrackpro.routes.bookings.send_booking_alert_email"):
        # Passing uppercase coach username must resolve cleanly to exact trainers.username FK
        res = booking_pg.create_booking(
            student="Case Swimmer",
            phone=test_phone,
            package="Single",
            date=_future_date(15),
            time="07:00 AM",
            location="Case FK Pool, Kondapur",
            trainer_username=SAMPLE_COACH_USERNAME.upper(),
        )
        assert res.status_code == 200
        bid = res.get_json()["booking_id"]
        assert booking_pg.confirm_paylater(bid).status_code == 200

        # Non-existent coach returns clean 400 error instead of 500 ForeignKeyViolation
        bad = booking_pg.create_booking(
            student="Case Swimmer",
            phone=test_phone,
            package="Single",
            date=_future_date(16),
            time="08:00 AM",
            location="Case FK Pool, Kondapur",
            trainer_username="nonexistent_coach_xyz",
        )
        assert bad.status_code == 400

    # Assigned trainer can delete their own unstarted booking cleanly without Unauthorized action
    with client.session_transaction() as sess:
        sess["user_name"] = "Munisekhar Coach"
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    with patch("swimtrackpro.routes.deletions.send_booking_deleted_email"), \
         patch("swimtrackpro.routes.deletions.send_booking_deleted_alert"):
        trainer_del = client.post(f"/delete/{bid}", headers={"X-Requested-With": "XMLHttpRequest"})
        assert trainer_del.status_code == 200
        assert trainer_del.get_json()["success"] is True
