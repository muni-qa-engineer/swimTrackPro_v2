"""Read-only Swimmer Demo Mode sample data & session helpers (no database writes)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from flask import session

from repositories import trainer_repo

DEMO_SWIMMER_PHONE = "9000000000"
DEMO_SWIMMER_NAME = "Aarav (Demo)"
DEMO_SWIMMER_ID = "STPDEMO1"


def is_demo_session():
    """Return True when the active request is running inside Swimmer Demo Mode."""
    return bool(session.get("is_demo_mode"))


def _primary_demo_coach():
    coaches = trainer_repo.list_approved_coaches()
    if coaches:
        return coaches[0]["username"], coaches[0]["name"]
    return "asdf", "Munisekhar"


def get_demo_swimmer_account():
    """In-memory swimmer profile object matching accounts schema for Profile & ID Card."""
    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    return {
        "id": -1,
        "phone": DEMO_SWIMMER_PHONE,
        "owner_name": DEMO_SWIMMER_NAME,
        "email": "demo.swimmer@swimtrackpro.com",
        "email_verified": True,
        "phone_verified": True,
        "id_number": DEMO_SWIMMER_ID,
        "profile_pic_url": "",
        "swimming_goals": "Freestyle, Endurance, Breathing Control",
        "preferred_days": "Tuesday,Thursday,Saturday",
        "preferred_location": "Poulomi Avante Club Pool, Kokapet, Hyderabad",
        "skill_level": "Intermediate",
        "age": "10",
        "gender": "Male",
        "address": "Poulomi Avante Club Pool, Kokapet",
        "city": "Hyderabad",
        "state": "Telangana",
        "emergency_name": "Parent Contact",
        "emergency_phone": "9888877777",
        "account_status": "Active",
        "tour_completed": True,
        "login_count": 1,
        "created_at": ist_now,
    }


def get_demo_swimmer_students():
    return [
        {"id": -101, "name": "Aarav", "student_name": "Aarav", "skill_level": "Intermediate", "is_blocked": False},
        {"id": -102, "name": "Diya", "student_name": "Diya", "skill_level": "Beginner", "is_blocked": False},
    ]


def get_demo_swimmer_locations():
    return [
        {
            "id": -201,
            "label": "Home Community Pool",
            "address": "Poulomi Avante Club Pool, Kokapet, Hyderabad",
            "latitude": 17.3949,
            "longitude": 78.3347,
            "is_default": True,
        }
    ]


def get_demo_swimmer_bookings():
    """Generate dynamic, date-relative Swimmer Demo bookings across Active, Completed & Booked."""
    ist_today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    coach_username, coach_name = _primary_demo_coach()

    # Active Monthly pack: 4 completed sessions, 1 missed (make-up available), 7 upcoming
    past_dates = [(ist_today - timedelta(days=d)).strftime("%Y-%m-%d") for d in (12, 9, 7, 4)]
    missed_date = (ist_today - timedelta(days=2)).strftime("%Y-%m-%d")
    future_dates = [(ist_today + timedelta(days=d)).strftime("%Y-%m-%d") for d in (1, 3, 5, 8, 10, 12, 15)]
    active_cal = sorted(past_dates + [missed_date] + future_dates)
    active_start = active_cal[0]
    active_end = active_cal[-1]

    # Completed Demo pack
    comp_date = (ist_today - timedelta(days=20)).strftime("%Y-%m-%d")

    # Upcoming Unpaid Single session
    single_date = (ist_today + timedelta(days=4)).strftime("%Y-%m-%d")
    single_day_name = (ist_today + timedelta(days=4)).strftime("%A")

    return [
        {
            "id": "demo-booking-1",
            "booking_code": "STP-DEMO-01",
            "account_id": -1,
            "student_id": -101,
            "location_id": -201,
            "student": "Aarav",
            "owner_name": DEMO_SWIMMER_NAME,
            "owner_phone": DEMO_SWIMMER_PHONE,
            "email": "demo.swimmer@swimtrackpro.com",
            "owner_id_number": DEMO_SWIMMER_ID,
            "created_by": DEMO_SWIMMER_NAME,
            "trainer_username": coach_username,
            "trainer_name": coach_name,
            "start_date": active_start,
            "end_date": active_end,
            "package": "Monthly",
            "selected_days": "Tuesday,Thursday,Saturday",
            "location": "Poulomi Avante Club Pool, Kokapet, Hyderabad",
            "time": "06:00 PM",
            "persons": 1,
            "fee": 7500,
            "payment_status": "paid",
            "lifecycle_status": "active",
            "status": "Paid",
            "payment_request": "paid",
            "package_status": "ACTIVE",
            "pause_status": "ACTIVE",
            "attended_sessions": ",".join(past_dates),
            "calendar_dates": active_cal,
            "calendar_dates_override": "",
            "total_classes": 12,
            "completed_classes": 4,
            "remaining_classes": 7,
            "is_completed": False,
            "skipped_dates": [missed_date],
            "makeup_credits": [
                {
                    "id": -1,
                    "original_date": missed_date,
                    "status": "available",
                    "notes": "Demo make-up credit available for rescheduling",
                }
            ],
            "makeup_requests": [],
            "make_up_count": 1,
            "make_up_used_count": 0,
            "delete_requested": False,
            "delete_requested_by": "",
            "payment_reminder_sent": False,
            "pause_date": "",
            "auto_resume_date": "",
            "pause_reason": "",
            "pause_count": 0,
            "allocated_pause_days": 7,
            "used_pause_days": 0,
            "available_pause_days": 7,
            "total_skips_allowed": 1,
            "skip_remaining": 0,
            "is_monthly": True,
            "is_long_term": False,
            "available_credits_list": [
                {
                    "id": -1,
                    "original_date": missed_date,
                    "status": "available",
                    "created_at": None,
                    "notes": "Demo make-up credit available for rescheduling",
                }
            ],
            "expired_credits_list": [],
            "available_makeup_credits_count": 1,
            "expired_makeup_credits_count": 0,
            "used_makeup_dates": [],
            "original_end_date": active_end,
            "is_force_completed": False,
            "force_completed_classes": None,
            "payment_proof_url": "",
        },
        {
            "id": "demo-booking-3",
            "booking_code": "STP-DEMO-03",
            "account_id": -1,
            "student_id": -102,
            "location_id": -201,
            "student": "Diya",
            "owner_name": DEMO_SWIMMER_NAME,
            "owner_phone": DEMO_SWIMMER_PHONE,
            "email": "demo.swimmer@swimtrackpro.com",
            "owner_id_number": DEMO_SWIMMER_ID,
            "created_by": DEMO_SWIMMER_NAME,
            "trainer_username": coach_username,
            "trainer_name": coach_name,
            "start_date": single_date,
            "end_date": single_date,
            "package": "Single",
            "selected_days": single_day_name,
            "location": "Poulomi Avante Club Pool, Kokapet, Hyderabad",
            "time": "05:30 PM",
            "persons": 1,
            "fee": 750,
            "payment_status": "pay_later",
            "lifecycle_status": "booked",
            "status": "Not Paid",
            "payment_request": "pay_later",
            "package_status": "ACTIVE",
            "pause_status": "ACTIVE",
            "attended_sessions": "",
            "calendar_dates": [single_date],
            "calendar_dates_override": "",
            "total_classes": 1,
            "completed_classes": 0,
            "remaining_classes": 1,
            "is_completed": False,
            "skipped_dates": [],
            "makeup_credits": [],
            "makeup_requests": [],
            "make_up_count": 0,
            "make_up_used_count": 0,
            "delete_requested": False,
            "delete_requested_by": "",
            "payment_reminder_sent": False,
            "pause_date": "",
            "auto_resume_date": "",
            "pause_reason": "",
            "pause_count": 0,
            "allocated_pause_days": 0,
            "used_pause_days": 0,
            "available_pause_days": 0,
            "total_skips_allowed": 0,
            "skip_remaining": 0,
            "is_monthly": False,
            "is_long_term": False,
            "available_credits_list": [],
            "expired_credits_list": [],
            "available_makeup_credits_count": 0,
            "expired_makeup_credits_count": 0,
            "used_makeup_dates": [],
            "original_end_date": single_date,
            "is_force_completed": False,
            "force_completed_classes": None,
            "payment_proof_url": "",
        },
        {
            "id": "demo-booking-2",
            "booking_code": "STP-DEMO-02",
            "account_id": -1,
            "student_id": -102,
            "location_id": -201,
            "student": "Diya",
            "owner_name": DEMO_SWIMMER_NAME,
            "owner_phone": DEMO_SWIMMER_PHONE,
            "email": "demo.swimmer@swimtrackpro.com",
            "owner_id_number": DEMO_SWIMMER_ID,
            "created_by": DEMO_SWIMMER_NAME,
            "trainer_username": coach_username,
            "trainer_name": coach_name,
            "start_date": comp_date,
            "end_date": comp_date,
            "package": "Demo",
            "selected_days": (ist_today - timedelta(days=20)).strftime("%A"),
            "location": "Poulomi Avante Club Pool, Kokapet, Hyderabad",
            "time": "07:00 AM",
            "persons": 1,
            "fee": 500,
            "payment_status": "paid",
            "lifecycle_status": "completed",
            "status": "Paid",
            "payment_request": "paid",
            "package_status": "COMPLETED",
            "pause_status": "ACTIVE",
            "attended_sessions": comp_date,
            "calendar_dates": [comp_date],
            "calendar_dates_override": "",
            "total_classes": 1,
            "completed_classes": 1,
            "remaining_classes": 0,
            "is_completed": True,
            "skipped_dates": [],
            "makeup_credits": [],
            "makeup_requests": [],
            "make_up_count": 0,
            "make_up_used_count": 0,
            "delete_requested": False,
            "delete_requested_by": "",
            "payment_reminder_sent": False,
            "pause_date": "",
            "auto_resume_date": "",
            "pause_reason": "",
            "pause_count": 0,
            "allocated_pause_days": 0,
            "used_pause_days": 0,
            "available_pause_days": 0,
            "total_skips_allowed": 0,
            "skip_remaining": 0,
            "is_monthly": False,
            "is_long_term": False,
            "available_credits_list": [],
            "expired_credits_list": [],
            "available_makeup_credits_count": 0,
            "expired_makeup_credits_count": 0,
            "used_makeup_dates": [],
            "original_end_date": comp_date,
            "is_force_completed": True,
            "force_completed_classes": 1,
            "payment_proof_url": "",
        },
    ]
