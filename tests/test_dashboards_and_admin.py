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
    admin_html = client.get("/").get_data(as_text=True)
    assert "admin-crm-sidebar" in admin_html
    assert "adminSidebarHideBtn" in admin_html
    assert "adminSidebarShowBtn" in admin_html
    assert "Payment Proof" in admin_html
    assert "bookingsByPackageChart" in admin_html
    assert "paymentSplitChart" in admin_html
    assert "weekdayBarChart" in admin_html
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
    landing_html = client.get("/").get_data(as_text=True)
    assert "carousel-item" in landing_html
    assert "url('')" not in landing_html
    if "gallery-item-card" in landing_html:
        assert "https://res.cloudinary.com/" in landing_html or 'src="/static/images/' in landing_html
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


def test_welcome_greeting_first_time_vs_returning_only_on_login(client, cleanup_phones):
    test_phone = "9990006677"
    cleanup_phones.append(test_phone)
    login = LoginPage(client)

    # 1. First-time login shows "Welcome ..." once
    login.login_guest("Greet Tester", test_phone)
    first_dash = client.get("/").get_data(as_text=True)
    assert "Welcome Greet Tester!" in first_dash
    assert 'id="welcomeModalFTUE"' in first_dash

    # 2. Navigating to another page and returning to dashboard never re-shows greeting
    assert client.get("/booking").status_code == 200
    revisit_1 = client.get("/").get_data(as_text=True)
    assert 'id="welcomeModalFTUE"' not in revisit_1
    assert 'id="welcomeToastReturning"' not in revisit_1
    assert "Welcome back" not in revisit_1

    # 3. Logging out and logging in again as existing user shows "Welcome back, ..."
    login.logout()
    login.login_guest("Greet Tester", test_phone)
    return_dash = client.get("/").get_data(as_text=True)
    assert 'id="welcomeToastReturning"' in return_dash
    assert "Welcome back, Greet Tester!" in return_dash
    assert "Ready for your next swim session?" in return_dash
    assert 'id="welcomeModalFTUE"' not in return_dash

    # 4. Navigating to /my-bookings and returning to / never re-shows "Welcome back"
    assert client.get("/my-bookings").status_code == 200
    revisit_2 = client.get("/").get_data(as_text=True)
    assert 'id="welcomeToastReturning"' not in revisit_2
    assert "Welcome back" not in revisit_2


def test_notices_auto_delete_after_seven_days(client, cleanup_notices):
    from core.db import db_cursor
    from repositories import notice_repo

    old_msg = "STP_V2_EXPIRED_NOTICE_8D"
    fresh_msg = "STP_V2_FRESH_NOTICE_TODAY"
    cleanup_notices.extend([old_msg, fresh_msg])

    with db_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO notices (author_type, author_name, author_id, message, created_at) "
            "VALUES ('admin', 'Academy Admin', 'admin', %s, CURRENT_TIMESTAMP - INTERVAL '8 days')",
            (old_msg,),
        )
        cur.execute(
            "INSERT INTO notices (author_type, author_name, author_id, message, created_at) "
            "VALUES ('admin', 'Academy Admin', 'admin', %s, CURRENT_TIMESTAMP)",
            (fresh_msg,),
        )

    LoginPage(client).login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
    notice_repo.purge_expired_notices(force=True)
    data = client.get("/api/v1/notices").get_json()
    messages = [n["message"] for n in data["all_notices"]]
    assert fresh_msg in messages
    assert old_msg not in messages

    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM notices WHERE message = %s", (old_msg,))
        assert cur.fetchone()[0] == 0
