"""Page Object for Role Dashboards, Notices, and Coach Favorites."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class DashboardPage(BasePage):
    def open(self):
        return self.get(ROUTES["home"])

    def toggle_favorite(self, trainer_username):
        return self.post_json("/api/toggle_favorite_coach", {"trainer_username": trainer_username})

    def confirm_session(self, booking_id, session_date, status="completed"):
        return self.post_json(
            "/api/coach/confirm_session",
            {"booking_id": booking_id, "session_date": session_date, "status": status},
        )

    def complete_tour(self):
        return self.post_json("/api/complete_tour", {})

    def list_notices(self):
        return self.get(ROUTES["notices"])

    def post_notice(self, message):
        return self.post_json(ROUTES["notices"], {"message": message})

    def mark_notices_read(self, notice_ids):
        return self.post_json("/api/v1/notices/mark-read", {"notice_ids": notice_ids})
