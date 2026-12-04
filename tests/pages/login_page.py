"""Page Object for Login & Landing actions."""

from tests.config import ROUTES
from tests.pages.base_page import BasePage


class LoginPage(BasePage):
    def open(self):
        return self.get(ROUTES["home"])

    def open_canonical(self):
        return self.get(ROUTES["pages_home"])

    def login_guest(self, name, phone, follow_redirects=False):
        return self.post(
            ROUTES["login"],
            data={"role": "guest", "name": name, "phone": phone},
            follow_redirects=follow_redirects,
        )

    def login_trainer(self, username, password, follow_redirects=False):
        return self.post(
            ROUTES["login"],
            data={"role": "trainer", "name": username, "password": password},
            follow_redirects=follow_redirects,
        )

    def login_admin(self, username, password, follow_redirects=False):
        return self.post(
            ROUTES["login"],
            data={"role": "admin", "name": username, "password": password},
            follow_redirects=follow_redirects,
        )

    def logout(self):
        return self.get(ROUTES["logout"], follow_redirects=False)

    def check_phone_status(self, phone):
        return self.post_json("/api/v1/auth/check-phone", {"phone": phone})
