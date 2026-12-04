"""Centralized test configuration pointing strictly to isolated stp_v2 schema."""

import os
from core.config import Config

TEST_SCHEMA = os.getenv("TEST_DB_SCHEMA", "stp_v2")
ADMIN_USERNAME = Config.ADMIN_USERNAME
ADMIN_PASSWORD = Config.ADMIN_PASSWORD
SAMPLE_COACH_USERNAME = "asdf"
SAMPLE_GUEST_NAME = "Munisekhar"
SAMPLE_GUEST_PHONE = "9164551387"

ROUTES = {
    "home": "/",
    "pages_home": "/pages/home",
    "healthz": "/healthz",
    "api_health": "/api/v1/health",
    "login": "/login",
    "logout": "/logout",
    "booking": "/booking",
    "pages_booking": "/pages/booking",
    "my_bookings": "/my-bookings",
    "pages_my_bookings": "/pages/my-bookings",
    "calendar": "/calendar",
    "pages_calendar": "/pages/calendar",
    "payments": "/payments",
    "pages_payments": "/pages/payments",
    "profile": "/profile",
    "pages_profile": "/pages/profile",
    "about_trainer": "/about-trainer",
    "guest_forgot_details": "/guest-forgot-details",
    "slots_conflict": "/api/v1/slots/check-conflict",
    "slots_available": "/api/v1/slots/available",
    "locations": "/api/v1/locations",
    "pricing": "/api/v1/pricing",
    "pricing_quote": "/api/v1/pricing/quote",
    "notices": "/api/v1/notices",
}
