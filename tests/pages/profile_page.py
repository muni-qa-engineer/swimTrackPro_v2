"""Page Object for Profile, Client Locations, and Digital ID Card."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class ProfilePage(BasePage):
    def open(self):
        return self.get(ROUTES["profile"])

    def open_canonical(self):
        return self.get(ROUTES["pages_profile"])

    def update_guest(self, **fields):
        return self.post(ROUTES["profile"], data=fields, follow_redirects=False)

    def get_id_card(self):
        return self.get("/api/my_id_card")

    def list_locations(self):
        return self.get(ROUTES["locations"])

    def save_location(self, address, label="My Pool"):
        return self.post_json(ROUTES["locations"], {"address": address, "label": label})

    def delete_location(self, loc_id):
        return self.delete(f"{ROUTES['locations']}/{loc_id}")
