"""Page Object Model wrappers for SwimTrackPro integration & E2E tests."""

from tests.pages.base_page import BasePage
from tests.pages.booking_page import BookingPage
from tests.pages.dashboard_page import DashboardPage
from tests.pages.guest_recovery_page import GuestRecoveryPage
from tests.pages.login_page import LoginPage
from tests.pages.my_bookings_page import MyBookingsPage
from tests.pages.profile_page import ProfilePage

__all__ = [
    "BasePage",
    "LoginPage",
    "GuestRecoveryPage",
    "BookingPage",
    "MyBookingsPage",
    "ProfilePage",
    "DashboardPage",
]
