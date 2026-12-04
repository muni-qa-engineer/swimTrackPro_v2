"""Page Object for Guest Forgot Details OTP Recovery workflow."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class GuestRecoveryPage(BasePage):
    def open(self):
        return self.get(ROUTES["guest_forgot_details"])

    def lookup(self, phone):
        return self.post_json("/api/v1/auth/recovery/lookup", {"phone": phone})

    def send_otp(self, phone, email=""):
        return self.post_json("/api/v1/auth/recovery/send-otp", {"phone": phone, "email": email})

    def verify_otp(self, phone, otp, email=""):
        return self.post_json("/api/v1/auth/recovery/verify-otp", {"phone": phone, "otp": otp, "email": email})
