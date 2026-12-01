import unittest
import os
import sys
import uuid
import random
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import app
from swimtrackpro.runtime import get_pg_connection


class TestGuestMyBookingsFixes(unittest.TestCase):
    def setUp(self):
        app.app.config['TESTING'] = True
        app.app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.app.test_client()
        self.test_phone = f"9{random.randint(100000000, 999999999)}"
        self.test_user = f"TestGuest_{uuid.uuid4().hex[:6]}"
        self.created_booking_ids = []

    def tearDown(self):
        conn = get_pg_connection()
        cur = conn.cursor()
        for bid in self.created_booking_ids:
            cur.execute("DELETE FROM bookings WHERE id = %s", (bid,))
        cur.execute("DELETE FROM bookings WHERE owner_phone = %s OR student_name = %s", (self.test_phone, self.test_user))
        cur.execute("DELETE FROM students WHERE owner_phone = %s OR student_name = %s", (self.test_phone, self.test_user))
        conn.commit()
        conn.close()

    def _insert_booking(self, booking_id, package='Demo', start_date=None, time_str='09:00 AM', status='Paid', pkg_status='ACTIVE', attended=None):
        if start_date is None:
            start_date = (datetime.now(ZoneInfo('Asia/Kolkata')).date() + timedelta(days=3)).strftime('%Y-%m-%d')
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO bookings (
                id, booking_code, student_name, created_by, start_date, end_date,
                package, selected_days, location, persons, time, fee, status,
                payment_request, package_status, attended_sessions, owner_name, owner_phone, email, trainer_username
            ) VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s
            )
        """, (
            booking_id, f"STP{random.randint(10000, 99999)}", self.test_user, self.test_user,
            start_date, start_date, package, 'Monday', 'Test Pool', 1, time_str,
            0 if package == 'Demo' else 750, status, 'paid' if status == 'Paid' else 'unconfirmed',
            pkg_status, attended, self.test_user, self.test_phone, 'test@example.com', 'asdf'
        ))
        conn.commit()
        conn.close()
        self.created_booking_ids.append(booking_id)

    def _login_guest(self):
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = self.test_phone
            sess['user_name'] = self.test_user
            sess['id_number'] = 'STPS9876'

    def test_guest_can_delete_upcoming_booked_session(self):
        """Issue 1: Guest should be able to delete an upcoming booking even when status='Paid' and package_status='ACTIVE'."""
        self._login_guest()
        bid = f"test-del-ok-{uuid.uuid4().hex[:8]}"
        self._insert_booking(bid, package='Demo', status='Paid', pkg_status='ACTIVE', attended=None)

        res = self.client.post(f"/delete/{bid}", headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertTrue(payload.get('success'))

        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM bookings WHERE id = %s", (bid,))
        self.assertIsNone(cur.fetchone())
        conn.close()

    def test_guest_cannot_delete_attended_or_active_booking(self):
        """Issue 1 safety: Guest still cannot delete a booking that has attended sessions or status='Active'."""
        self._login_guest()
        bid = f"test-del-blk-{uuid.uuid4().hex[:8]}"
        today_str = datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y-%m-%d')
        self._insert_booking(bid, package='Monthly', start_date=today_str, status='Paid', pkg_status='ACTIVE', attended=today_str)

        res = self.client.post(f"/delete/{bid}", headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(res.status_code, 400)
        payload = res.get_json()
        self.assertFalse(payload.get('success'))
        self.assertIn('Active bookings cannot be deleted', payload.get('error', ''))

    def test_cannot_book_or_renew_past_time_slot_today(self):
        """Issue 2: Booking or renewing an already-passed time slot on today's date must be rejected."""
        self._login_guest()
        ist_tz = ZoneInfo('Asia/Kolkata')
        today_str = datetime.now(ist_tz).strftime('%Y-%m-%d')

        bid = f"test-renew-past-{uuid.uuid4().hex[:8]}"
        self._insert_booking(bid, package='Single', start_date=today_str, time_str='09:00 AM', status='Paid')

        # Simulate current IST time is 10:30 AM (after 09:00 AM)
        fake_now = datetime.strptime(f"{today_str} 10:30:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=ist_tz)

        with patch('swimtrackpro.routes.bookings.datetime') as mock_dt:
            mock_dt.now.return_value = fake_now
            mock_dt.strptime = datetime.strptime
            mock_dt.combine = datetime.combine
            mock_dt.today.return_value = fake_now

            # Attempt AJAX booking at 09:00 AM today
            book_res = self.client.post('/book', data={
                'student': self.test_user,
                'phone': self.test_phone,
                'package': 'Single',
                'date': today_str,
                'time': '09:00 AM',
                'persons': '1',
                'location': 'Test Pool',
                'trainer_username': 'asdf',
                'is_ajax': 'true'
            })
            self.assertEqual(book_res.status_code, 400)
            self.assertIn('already passed', book_res.get_json().get('error', ''))

            # Attempt renewing previous 09:00 AM Single booking starting today
            renew_res = self.client.post('/booking/renew', data={
                'booking_id': bid,
                'start_date': today_str
            }, follow_redirects=False)
            self.assertEqual(renew_res.status_code, 302)
            self.assertIn(f'/booking?renew_from={bid}', renew_res.headers.get('Location', ''))

    def test_demo_allowed_only_once_per_user(self):
        """Issue 3: Second Demo booking and Demo renewal must be blocked."""
        self._login_guest()
        future_date = (datetime.now(ZoneInfo('Asia/Kolkata')).date() + timedelta(days=4)).strftime('%Y-%m-%d')
        bid = f"test-demo-once-{uuid.uuid4().hex[:8]}"
        self._insert_booking(bid, package='Demo', start_date=future_date, time_str='06:00 AM', status='Paid')

        # 1. Attempting another Demo via /book fails
        book_res = self.client.post('/book', data={
            'student': self.test_user,
            'phone': self.test_phone,
            'package': 'Demo',
            'date': future_date,
            'time': '07:00 AM',
            'persons': '1',
            'location': 'Test Pool',
            'trainer_username': 'asdf',
            'is_ajax': 'true'
        })
        self.assertEqual(book_res.status_code, 400)
        self.assertIn('only once', book_res.get_json().get('error', '').lower())

        # 2. Attempting to renew a Demo booking via /booking/renew redirects to regular package selection
        renew_res = self.client.post('/booking/renew', data={
            'booking_id': bid,
            'start_date': future_date
        }, follow_redirects=False)
        self.assertEqual(renew_res.status_code, 302)
        self.assertIn(f'/booking?renew_from={bid}&package=Monthly', renew_res.headers.get('Location', ''))

        # 3. /booking page disables Demo option when user has already used Demo
        page_res = self.client.get('/booking')
        self.assertEqual(page_res.status_code, 200)
        html = page_res.data.decode('utf-8')
        self.assertIn('Already Availed', html)


if __name__ == '__main__':
    unittest.main()
