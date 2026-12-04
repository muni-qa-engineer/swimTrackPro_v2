"""Page Object for My Bookings & Lifecycle actions."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class MyBookingsPage(BasePage):
    def open(self):
        return self.get(ROUTES["my_bookings"])

    def open_canonical(self):
        return self.get(ROUTES["pages_my_bookings"])

    def pause(self, booking_id, pause_days=7, reason="Travel", start_date=""):
        return self.post_json(
            "/booking/pause",
            {"booking_id": booking_id, "pause_days": pause_days, "reason": reason, "start_date": start_date},
        )

    def resume(self, booking_id):
        return self.post_json("/booking/resume", {"booking_id": booking_id})

    def delete(self, booking_id):
        return self.post_json(f"/delete/{booking_id}", {})

    def force_complete(self, booking_id, classes_done=4, amount_collected=1000, notes="Done"):
        return self.post_json(
            f"/booking/force_complete/{booking_id}",
            {"classes_done": classes_done, "amount_collected": amount_collected, "notes": notes},
        )

    def force_delete(self, booking_id, classes_done=0, amount_collected=0, notes="Cleanup"):
        return self.post_json(
            f"/booking/force_delete/{booking_id}",
            {"classes_done": classes_done, "amount_collected": amount_collected, "notes": notes},
        )
