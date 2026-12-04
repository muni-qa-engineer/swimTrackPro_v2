"""POM Tests: Role Dashboards, Notice Board CRUD, Coach Favorites, Payments, & SEO Pages."""

from tests.config import ADMIN_PASSWORD, ADMIN_USERNAME, SAMPLE_COACH_USERNAME, SAMPLE_GUEST_NAME, SAMPLE_GUEST_PHONE
from tests.pages import DashboardPage, LoginPage


def test_all_role_dashboards_and_secondary_views(client):
    login = LoginPage(client)
    dash = DashboardPage(client)

    # Guest
    login.login_guest(SAMPLE_GUEST_NAME, SAMPLE_GUEST_PHONE)
    for route in ("/", "/booking", "/pages/booking", "/my-bookings", "/pages/my-bookings", "/calendar", "/payments", "/profile", "/about-trainer"):
        assert client.get(route).status_code == 200
    assert dash.complete_tour().status_code == 200
    login.logout()

    # Trainer
    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME
    for route in ("/", "/my-bookings", "/calendar", "/payments", "/profile", "/about-trainer", "/api/coach/pending_confirmations"):
        assert client.get(route).status_code == 200
    login.logout()

    # Admin
    login.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    for route in ("/", "/booking", "/my-bookings", "/calendar", "/payments", "/profile", "/promo"):
        assert client.get(route).status_code == 200


def test_favorite_coach_toggle_and_notice_lifecycle(client, cleanup_phones, cleanup_notices):
    test_phone = "9990007788"
    cleanup_phones.append(test_phone)
    test_notice = "STP_V2_TEST_NOTICE_DOORSTEP_COACH"
    cleanup_notices.append(test_notice)

    login = LoginPage(client)
    dash = DashboardPage(client)

    # Toggle favorite coach twice -> added then removed cleanly
    login.login_guest("Fav Tester", test_phone)
    add_fav = dash.toggle_favorite(SAMPLE_COACH_USERNAME)
    assert add_fav.status_code == 200
    assert add_fav.get_json()["action"] == "added"

    rem_fav = dash.toggle_favorite(SAMPLE_COACH_USERNAME)
    assert rem_fav.status_code == 200
    assert rem_fav.get_json()["action"] == "removed"
    login.logout()

    # Admin posts notice -> guest reads & marks read -> admin deletes notice
    login.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    post_res = dash.post_notice(test_notice)
    assert post_res.status_code == 200
    assert post_res.get_json()["success"] is True

    notices_list = dash.list_notices().get_json()["all_notices"]
    created = next((n for n in notices_list if n["message"] == test_notice), None)
    assert created is not None
    login.logout()

    login.login_guest("Fav Tester", test_phone)
    assert dash.mark_notices_read([created["id"]]).status_code == 200
    login.logout()

    login.login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    del_res = client.post(f"/api/v1/notices/{created['id']}/delete", headers={"X-Requested-With": "XMLHttpRequest"})
    assert del_res.status_code == 200
    assert del_res.get_json()["success"] is True


def test_public_info_and_seo_routes(client):
    for path in (
        "/about",
        "/about-swimming",
        "/help",
        "/faq",
        "/terms-agreement",
        "/register",
        "/forgot-password",
        "/guest-forgot-details",
        "/swimming-coaches-hyderabad",
        "/swimming-classes-hyderabad",
        "/robots.txt",
        "/sitemap.xml",
    ):
        assert client.get(path).status_code == 200
