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


def test_completed_paid_booking_shows_paid_and_not_in_approvals(client, cleanup_phones):
    from core.db import db_cursor
    from repositories import booking_repo
    from services.dashboard_service import get_trainer_dashboard_data

    test_phone = "9990007788"
    cleanup_phones.append(test_phone)
    bid = "test-pc-booking-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Paid Completed Owner", "STP_TEST_PC"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Completed Swimmer"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status, is_force_completed
            ) VALUES (
                %s, 'STP-PC-1', %s, %s, %s,
                'Monthly', 'Sat,Sun', 'Test Pool, Hyderabad', CURRENT_DATE - INTERVAL '30 days', CURRENT_DATE - INTERVAL '1 day', '06:00 AM',
                1, 4500, 'paid', 'completed', TRUE
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME),
        )

    # 1. Repo label stays 'Paid' (never 'Completed')
    b = booking_repo.get_booking_by_id(bid)
    assert b["status"] == "Paid"
    assert b["payment_status"] == "paid"
    assert b["is_completed"] is True

    # 2. Trainer dashboard excludes paid completed booking from pending_payments Approvals Needed
    trainer_ctx = get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)
    pending_ids = {str(p["id"]) for p in trainer_ctx["pending_payments"]}
    assert str(bid) not in pending_ids

    # 3. /payments renders Paid (and never Completed) for this booking
    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME
    pay_html = client.get("/payments").get_data(as_text=True)
    assert "Completed Swimmer" in pay_html
    assert ">Paid<" in pay_html
    assert ">Completed<" not in pay_html
    LoginPage(client).logout()

    # 4. Guest /my-bookings shows Paid (not Unpaid) and no Pay Now CTA
    LoginPage(client).login_guest("Paid Completed Owner", test_phone)
    mb_html = client.get("/my-bookings").get_data(as_text=True)
    assert "Completed Swimmer" in mb_html
    assert "💰 Paid" in mb_html
    assert "Pay Now (₹4500)" not in mb_html


def test_confirm_session_attendance_clears_pending_confirmation(client, cleanup_phones):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from core.db import db_cursor
    from services.dashboard_service import _parse_date_tokens, get_trainer_dashboard_data

    # Verify _parse_date_tokens handles comma-separated strings cleanly without char splitting
    assert _parse_date_tokens("2026-12-05") == {"2026-12-05"}
    assert _parse_date_tokens("2026-12-01, 2026-12-05") == {"2026-12-01", "2026-12-05"}

    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    if ist_now.hour < 2:
        return  # Edge window right after midnight IST; helper unit assertion already ran

    today_str = ist_now.strftime("%Y-%m-%d")
    day_abbr = ist_now.strftime("%a")
    past_start_time = (ist_now - timedelta(hours=2)).strftime("%I:00 %p")

    test_phone = "9990008899"
    cleanup_phones.append(test_phone)
    bid = "test-at-booking-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Attend Owner", "STP_TEST_AT"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "Attend Swimmer"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status
            ) VALUES (
                %s, 'STP-AT-1', %s, %s, %s,
                'Monthly', %s, 'Test Pool, Hyderabad', %s::date, (%s::date + INTERVAL '10 days'), %s,
                1, 5000, 'paid', 'booked'
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, day_abbr, today_str, today_str, past_start_time),
        )

    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    before = client.get("/api/coach/pending_confirmations").get_json()
    assert any(str(p["booking_id"]) == bid for p in before["pending_confirmations"])

    resp = client.post(
        "/api/coach/confirm_session",
        json={"booking_id": bid, "session_date": today_str, "status": "completed"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["success"] is True

    after = client.get("/api/coach/pending_confirmations").get_json()
    assert not any(str(p["booking_id"]) == bid for p in after["pending_confirmations"])
    assert len(get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)["pending_confirmations"]) == len(after["pending_confirmations"])


def test_edit_booking_updates_payment_status_paid_and_unpaid(client, cleanup_phones):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from core.db import db_cursor
    from repositories import booking_repo

    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    future_date = (ist_now + timedelta(days=10)).strftime("%Y-%m-%d")
    day_abbr = (ist_now + timedelta(days=10)).strftime("%a")

    test_phone = "9990009911"
    cleanup_phones.append(test_phone)
    bid = "test-edit-ps-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Edit Payment Owner", "STP_TEST_EP"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "EditPay Swimmer"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status
            ) VALUES (
                %s, 'STP-EP-1', %s, %s, %s,
                'Single', %s, 'Edit Pool, Hyderabad', %s::date, %s::date, '05:00 PM',
                1, 750, 'paid', 'booked'
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, day_abbr, future_date, future_date),
        )

    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    # Flip booking-level Payment Status from Paid -> Not Paid (Unpaid)
    res_unpaid = client.post(
        f"/update/{bid}",
        data={
            "student": "EditPay Swimmer",
            "start_date": future_date,
            "end_date": future_date,
            "package": "Single",
            "selected_days": day_abbr,
            "location": "Edit Pool, Hyderabad",
            "time": "05:00 PM",
            "persons": "1",
            "fee": "750",
            "payment_status": "Not Paid",
            "trainer_username": SAMPLE_COACH_USERNAME,
        },
        follow_redirects=False,
    )
    assert res_unpaid.status_code == 302
    b_unpaid = booking_repo.get_booking_by_id(bid)
    assert b_unpaid["payment_status"] == "not_paid"
    assert b_unpaid["status"] == "Not Paid"

    edit_html = client.get(f"/edit/{bid}").get_data(as_text=True)
    assert '<option value="Not Paid" selected>Unpaid</option>' in edit_html

    # Coach dashboard Approvals Needed must immediately include the booking updated to Unpaid
    from services.dashboard_service import get_trainer_dashboard_data
    trainer_ctx = get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)
    assert any(str(p["id"]) == bid for p in trainer_ctx["pending_payments"])
    dash_html = client.get("/").get_data(as_text=True)
    assert "Approvals Needed" in dash_html
    assert "editpay swimmer" in dash_html.lower()
    assert "Payment Pending" in dash_html
    assert "Mark Paid" in dash_html

    # Flip booking-level Payment Status back from Unpaid -> Paid (and update date/multi-day list)
    new_date = (ist_now + timedelta(days=12)).strftime("%Y-%m-%d")
    res_paid = client.post(
        f"/update/{bid}",
        data={
            "student": "EditPay Swimmer",
            "date": new_date,
            "end_date": new_date,
            "package": "Monthly",
            "selected_days": ["Monday", "Wednesday"],
            "location": "Edit Pool, Hyderabad",
            "time": "05:00 PM",
            "persons": "1",
            "fee": "5000",
            "payment_status": "Paid",
            "trainer_username": SAMPLE_COACH_USERNAME,
        },
        follow_redirects=False,
    )
    assert res_paid.status_code == 302
    b_paid = booking_repo.get_booking_by_id(bid)
    assert b_paid["payment_status"] == "paid"
    assert b_paid["status"] == "Paid"
    assert b_paid["start_date"] == new_date
    assert b_paid["selected_days"] == "Monday,Wednesday"
    assert not any(str(p["id"]) == bid for p in get_trainer_dashboard_data(SAMPLE_COACH_USERNAME)["pending_payments"])

    # Opening /edit/<id> for Monthly must pre-select Monthly (not Demo!) and preserve Monday/Wednesday
    edit_monthly_html = client.get(f"/edit/{bid}").get_data(as_text=True)
    assert '<option value="Monthly" selected>' in edit_monthly_html
    assert '<option value="Demo" selected>' not in edit_monthly_html
    assert 'id="monday" checked' in edit_monthly_html
    assert 'id="wednesday" checked' in edit_monthly_html

    # Converting to Custom with Mon,Tue,Wed and re-opening /edit/<id> must pre-select Custom and Mon,Tue,Wed
    custom_end = (ist_now + timedelta(days=25)).strftime("%Y-%m-%d")
    res_custom = client.post(
        f"/update/{bid}",
        data={
            "student": "EditPay Swimmer",
            "date": new_date,
            "end_date": custom_end,
            "package": "Custom",
            "selected_days": ["Monday", "Tuesday", "Wednesday"],
            "location": "Edit Pool, Hyderabad",
            "time": "05:00 PM",
            "persons": "1",
            "fee": "4500",
            "payment_status": "Not Paid",
            "trainer_username": SAMPLE_COACH_USERNAME,
        },
        follow_redirects=False,
    )
    assert res_custom.status_code == 302
    edit_custom_html = client.get(f"/edit/{bid}").get_data(as_text=True)
    assert '<option value="Custom" selected>' in edit_custom_html
    assert '<option value="Demo" selected>' not in edit_custom_html
    assert 'id="monday" checked' in edit_custom_html
    assert 'id="tuesday" checked' in edit_custom_html
    assert 'id="wednesday" checked' in edit_custom_html
    assert 'value="4500"' in edit_custom_html


def test_landing_page_always_renders_swimmers_reviews_section(client, cleanup_phones):
    from core.cache import invalidate_cache
    from core.db import db_cursor

    # 1. Even with 0 written reviews, "What Our Swimmers Say" section stays visible
    invalidate_cache("reviews:")
    landing_empty = client.get("/").get_data(as_text=True)
    assert "What Our Swimmers Say" in landing_empty

    # 2. When a coach_feedback review exists, it renders inside "What Our Swimmers Say"
    test_phone = "9990005544"
    cleanup_phones.append(test_phone)
    with db_cursor(commit=True) as cur:
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "Reviewer Arjun", "STP_TEST_RV"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO coach_feedback (trainer_username, account_id, rating, comment)
            VALUES (%s, %s, 5, 'Amazing doorstep swim coaching experience!')
            ON CONFLICT (trainer_username, account_id) DO UPDATE SET comment = EXCLUDED.comment
            """,
            (SAMPLE_COACH_USERNAME, acc_id),
        )

    invalidate_cache("reviews:")
    invalidate_cache("coaches:")
    from repositories import trainer_repo
    coach_row = next(c for c in trainer_repo.list_approved_coaches() if c["username"].lower() == SAMPLE_COACH_USERNAME.lower())
    assert coach_row["review_count"] >= 1
    assert float(coach_row["rating"]) == 5.0
    landing_with_review = client.get("/").get_data(as_text=True)
    assert "What Our Swimmers Say" in landing_with_review
    assert "Amazing doorstep swim coaching experience!" in landing_with_review
    assert "Reviewer" in landing_with_review
    assert "5.0" in landing_with_review
    assert f"({coach_row['review_count']})" in landing_with_review


def test_my_bookings_renders_desktop_tile_cards_and_modal(client, cleanup_phones):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from core.db import db_cursor

    ist_now = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
    future_date = (ist_now + timedelta(days=9)).strftime("%Y-%m-%d")
    day_abbr = (ist_now + timedelta(days=9)).strftime("%a")

    test_phone = "9990003322"
    cleanup_phones.append(test_phone)
    bid = "test-tile-modal-001"

    with db_cursor(commit=True) as cur:
        cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute(
            "INSERT INTO accounts (phone, owner_name, id_number) VALUES (%s, %s, %s) RETURNING id",
            (test_phone, "TileOwner", "STP_TEST_TL"),
        )
        acc_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO students (account_id, student_name) VALUES (%s, %s) RETURNING id",
            (acc_id, "TileSwimmer"),
        )
        stu_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, account_id, student_id, trainer_username,
                package, selected_days, location_snapshot, start_date, end_date, session_time,
                persons, fee, payment_status, lifecycle_status
            ) VALUES (
                %s, 'STP-TL-1', %s, %s, %s,
                'Single', %s, 'Tile Pool, Hyderabad', %s::date, %s::date, '05:00 PM',
                1, 750, 'paid', 'booked'
            )
            """,
            (bid, acc_id, stu_id, SAMPLE_COACH_USERNAME, day_abbr, future_date, future_date),
        )

    with client.session_transaction() as sess:
        sess["user_name"] = SAMPLE_COACH_USERNAME
        sess["role"] = "trainer"
        sess["trainer_username"] = SAMPLE_COACH_USERNAME

    html = client.get("/my-bookings").get_data(as_text=True)
    assert "booking-group-card-wrap" in html
    assert "desktopGroupBookingsModal" in html
    assert "desktop-tile-hint" in html
    assert "@media (min-width: 992px)" in html


def test_swimmer_demo_mode_sandbox_and_read_only_guard(client):
    from core.db import db_cursor
    from services.demo_service import DEMO_SWIMMER_PHONE

    # 1. Landing page promotes Swimmer Demo CTA
    landing = client.get("/").get_data(as_text=True)
    assert "Try Swimmer Demo" in landing
    assert "/demo/swimmer" in landing

    # 2. Entering demo mode loads Swimmer Dashboard & all secondary views without DB pollution
    start = client.get("/demo/swimmer", follow_redirects=False)
    assert start.status_code == 302

    for route in ("/", "/my-bookings", "/calendar", "/payments", "/booking", "/profile", "/api/my_id_card"):
        res = client.get(route)
        assert res.status_code == 200, f"Demo route failed: {route}"

    dash_html = client.get("/").get_data(as_text=True)
    assert "DEMO MODE" in dash_html
    assert "Exit Demo" in dash_html

    id_card = client.get("/api/my_id_card").get_json()
    assert id_card["id_number"] == "STPDEMO1"

    # 3. State-changing POST/API actions are cleanly blocked in Demo Mode (read-only)
    api_block = client.post("/api/toggle_favorite_coach", json={"trainer_username": SAMPLE_COACH_USERNAME})
    assert api_block.status_code == 403
    assert api_block.get_json()["demo_mode"] is True

    form_block = client.post("/update_payment_status/demo-booking-1", data={"status": "Paid"}, follow_redirects=False)
    assert form_block.status_code == 302

    # Verify demo phone was never inserted into real accounts table
    with db_cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM accounts WHERE phone = %s", (DEMO_SWIMMER_PHONE,))
        assert cur.fetchone()[0] == 0

    # 4. Exiting demo clears session cleanly
    exit_resp = client.get("/demo/exit", follow_redirects=False)
    assert exit_resp.status_code == 302
    assert "Try Swimmer Demo" in client.get("/").get_data(as_text=True)
