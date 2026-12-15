"""Unit & end-to-end integration tests for built-in visitor and funnel analytics."""

from core.db import db_cursor
from repositories import visitor_repo
from tests.config import ADMIN_PASSWORD, ADMIN_USERNAME, SAMPLE_COACH_USERNAME
from tests.pages import LoginPage


def _cleanup_visitor_test_data(visitor_ids, paths):
    visitor_repo._ensure_visitor_tables()
    with db_cursor(commit=True) as cur:
        if visitor_ids:
            cur.execute("DELETE FROM visitor_events WHERE visitor_id = ANY(%s)", (list(visitor_ids),))
        if paths:
            cur.execute("DELETE FROM visitor_events WHERE path = ANY(%s)", (list(paths),))
            cur.execute("DELETE FROM visitor_daily_stats WHERE path = ANY(%s)", (list(paths),))


def test_visitor_helpers_bot_referrer_device_and_roles():
    assert visitor_repo.is_bot_user_agent("Googlebot/2.1 (+http://www.google.com/bot.html)") is True
    assert visitor_repo.is_bot_user_agent("curl/8.4.0") is True
    assert visitor_repo.is_bot_user_agent("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)") is False

    assert visitor_repo.should_skip_tracking(role="admin", path="/", user_agent="Mozilla/5.0") is True
    assert visitor_repo.should_skip_tracking(role="trainer", path="/", user_agent="Mozilla/5.0") is True
    assert visitor_repo.should_skip_tracking(role="guest", path="/static/app.js", user_agent="Mozilla/5.0") is True
    assert visitor_repo.should_skip_tracking(role="", path="/healthz", user_agent="Mozilla/5.0") is True
    assert visitor_repo.should_skip_tracking(role="guest", path="/about-swimming", user_agent="Mozilla/5.0") is False
    assert visitor_repo.should_skip_tracking(role=None, path="/", user_agent="Mozilla/5.0") is False

    assert visitor_repo.extract_referrer_domain("https://www.google.com/search?q=swim", "", "swimtrackpro.onrender.com") == "google.com"
    assert visitor_repo.extract_referrer_domain("https://swimtrackpro.onrender.com/about", "", "swimtrackpro.onrender.com") == "direct"
    assert visitor_repo.extract_referrer_domain("https://l.instagram.com/", "Instagram_Reels", "swimtrackpro.onrender.com") == "instagram_reels"

    assert visitor_repo.detect_device_type("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)") == "mobile"
    assert visitor_repo.detect_device_type("Mozilla/5.0 (iPad; CPU OS 16_0 like Mac OS X)") == "tablet"
    assert visitor_repo.detect_device_type("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)") == "desktop"


def test_visitor_analytics_e2e_public_exclusion_leave_and_30d_retention(client):
    test_vid = "v_test_analytics_001"
    test_sid = "s_test_session_001"
    old_vid = "v_test_old_31d"
    test_path = "/test-visit-landing-page"
    mobile_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"

    _cleanup_visitor_test_data([test_vid, old_vid], [test_path])

    try:
        # 1. Public page includes client analytics beacon script
        public_html = client.get("/").get_data(as_text=True)
        assert "initStpVisitorAnalytics" in public_html
        assert "/api/analytics/event" in public_html

        # 2. Anonymous visitor views landing page & opens Quick Book CTA
        pv_resp = client.post(
            "/api/analytics/event",
            json={
                "event_type": "page_view",
                "path": test_path,
                "visitor_id": test_vid,
                "visit_session_id": test_sid,
                "referrer": "https://www.google.com/search?q=swimming",
            },
            headers={"User-Agent": mobile_ua},
        )
        assert pv_resp.status_code == 200
        assert pv_resp.get_json()["tracked"] is True

        cta_resp = client.post(
            "/api/analytics/event",
            json={
                "event_type": "cta_booking",
                "path": test_path,
                "visitor_id": test_vid,
                "visit_session_id": test_sid,
            },
            headers={"User-Agent": mobile_ua},
        )
        assert cta_resp.status_code == 200
        assert cta_resp.get_json()["tracked"] is True

        # 3. Visitor leaves page via text/plain sendBeacon payload -> updates duration_sec on page_view
        leave_resp = client.post(
            "/api/analytics/event",
            data=f'{{"event_type":"page_leave","path":"{test_path}","visitor_id":"{test_vid}","visit_session_id":"{test_sid}","duration_sec":42}}',
            content_type="text/plain",
            headers={"User-Agent": mobile_ua},
        )
        assert leave_resp.status_code == 200
        assert leave_resp.get_json()["tracked"] is True

        with db_cursor() as cur:
            cur.execute(
                "SELECT event_type, duration_sec, referrer_domain, device_type FROM visitor_events WHERE visitor_id = %s ORDER BY id ASC",
                (test_vid,),
            )
            ev_rows = cur.fetchall()
            assert len(ev_rows) == 2
            assert ev_rows[0] == ("page_view", 42, "google.com", "mobile")
            assert ev_rows[1][0] == "cta_booking"

        # 4. Trainer sessions MUST be excluded from tracking & do not render beacon
        with client.session_transaction() as sess:
            sess["user_name"] = SAMPLE_COACH_USERNAME
            sess["role"] = "trainer"
            sess["trainer_username"] = SAMPLE_COACH_USERNAME
        trainer_html = client.get("/").get_data(as_text=True)
        assert "initStpVisitorAnalytics" not in trainer_html
        t_track = client.post(
            "/api/analytics/event",
            json={"event_type": "page_view", "path": test_path, "visitor_id": "v_should_skip_trainer"},
            headers={"User-Agent": mobile_ua},
        )
        assert t_track.status_code == 200
        assert t_track.get_json()["tracked"] is False

        # 5. Admin sessions MUST be excluded from tracking & Admin Reports shows Visitor Analytics panel
        client.get("/logout")
        LoginPage(client).login_admin(ADMIN_USERNAME, ADMIN_PASSWORD)
        a_track = client.post(
            "/api/analytics/event",
            json={"event_type": "page_view", "path": test_path, "visitor_id": "v_should_skip_admin"},
            headers={"User-Agent": mobile_ua},
        )
        assert a_track.status_code == 200
        assert a_track.get_json()["tracked"] is False

        admin_html = client.get("/").get_data(as_text=True)
        assert "initStpVisitorAnalytics" not in admin_html
        assert 'id="visitorAnalyticsPanel"' in admin_html
        assert test_path in admin_html
        assert "google.com" in admin_html
        assert "Opened Book" in admin_html

        # 6. 30-day retention purge deletes raw events >30 days old while preserving visitor_daily_stats
        with db_cursor(commit=True) as cur:
            cur.execute(
                """
                INSERT INTO visitor_events (visitor_id, event_type, path, created_at)
                VALUES (%s, 'page_view', %s, CURRENT_TIMESTAMP - INTERVAL '31 days')
                """,
                (old_vid, test_path),
            )
        deleted = visitor_repo.purge_expired_visitor_events(force=True)
        assert deleted >= 1

        with db_cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM visitor_events WHERE visitor_id = %s", (old_vid,))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT total_views, total_duration_sec FROM visitor_daily_stats WHERE path = %s", (test_path,))
            daily_row = cur.fetchone()
            assert daily_row is not None
            assert daily_row[0] == 1
            assert daily_row[1] == 42
    finally:
        _cleanup_visitor_test_data([test_vid, old_vid, "v_should_skip_trainer", "v_should_skip_admin"], [test_path])


def test_guest_login_records_server_conversion_event(client, cleanup_phones):
    test_phone = "9990004455"
    cleanup_phones.append(test_phone)

    try:
        LoginPage(client).login_guest("Analytics Guest", test_phone)
        with db_cursor() as cur:
            cur.execute(
                "SELECT event_type, is_authenticated, user_label FROM visitor_events WHERE user_label = %s ORDER BY id DESC LIMIT 1",
                ("Analytics Guest",),
            )
            row = cur.fetchone()
            assert row is not None
            assert row == ("login_success", True, "Analytics Guest")
    finally:
        with db_cursor(commit=True) as cur:
            cur.execute("DELETE FROM visitor_events WHERE user_label = %s", ("Analytics Guest",))
            cur.execute(
                """
                UPDATE visitor_daily_stats
                SET login_submits = GREATEST(0, login_submits - 1)
                WHERE stat_date = (CURRENT_TIMESTAMP::timestamptz AT TIME ZONE 'Asia/Kolkata')::date
                  AND path = '/login'
                """
            )
