"""Page Object for Booking creation, slot conflict checks, locations, and checkout."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class BookingPage(BasePage):
    def open(self):
        return self.get(ROUTES["booking"])

    def open_canonical(self):
        return self.get(ROUTES["pages_booking"])

    def create_booking(self, **fields):
        payload = {
            "student": "Test Swimmer",
            "phone": "9876543210",
            "package": "Single",
            "date": "2026-12-28",
            "time": "07:00 AM",
            "location": "My Home Society Pool",
            "trainer_username": "asdf",
            "persons": "1",
            "is_ajax": "true",
        }
        payload.update(fields)
        return self.post(ROUTES["booking"].replace("/booking", "/book"), data=payload)

    def check_conflict(self, trainer_username, date_str, time_str, location_str, student="", end_date="", selected_days=""):
        return self.post_json(
            ROUTES["slots_conflict"],
            {
                "trainer_username": trainer_username,
                "date": date_str,
                "end_date": end_date or date_str,
                "selected_days": selected_days,
                "time": time_str,
                "location": location_str,
                "student": student,
            },
        )

    def available_slots(self, trainer_username, date_str, location_str=""):
        return self.get(
            f"{ROUTES['slots_available']}?trainer_username={trainer_username}&date={date_str}&location={location_str}"
        )

    def demo_eligibility(self, phone="", name=""):
        return self.get(f"/api/v1/bookings/demo-eligibility?phone={phone}&name={name}")

    def confirm_paylater(self, booking_id):
        return self.post_json(f"/booking/confirm_paylater/{booking_id}", {})

    def confirm_paynow(self, booking_id):
        return self.post_json(f"/booking/confirm_paynow/{booking_id}", {})

    def cancel(self, booking_id):
        return self.post_json(f"/booking/cancel/{booking_id}", {})
