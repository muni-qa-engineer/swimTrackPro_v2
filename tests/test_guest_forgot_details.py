import os
import sys
import uuid
import random
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import app
from swimtrackpro.runtime import get_pg_connection


class TestGuestForgotDetails(unittest.TestCase):
    def setUp(self):
        app.app.config['TESTING'] = True
        app.app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.app.test_client()
        self.test_phone = f"9{random.randint(100000000, 999999999)}"
        self.test_user = f"RecoverGuest_{uuid.uuid4().hex[:6]}"
        self.test_email = f"recover_{uuid.uuid4().hex[:8]}@example.com"
        self.other_email = f"attacker_{uuid.uuid4().hex[:8]}@example.com"
        self.created_booking_id = f"test-rec-{uuid.uuid4().hex[:8]}"

    def tearDown(self):
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute("DELETE FROM bookings WHERE id = %s OR owner_phone = %s", (self.created_booking_id, self.test_phone))
        cur.execute("DELETE FROM students WHERE owner_phone = %s", (self.test_phone,))
        cur.execute("DELETE FROM swimmer_profiles WHERE phone = %s", (self.test_phone,))
        cur.execute("DELETE FROM user_activity WHERE phone = %s", (self.test_phone,))
        cur.execute("DELETE FROM password_reset_otps WHERE LOWER(email) IN (LOWER(%s), LOWER(%s))", (self.test_email, self.other_email))
        conn.commit()
        conn.close()

    def _seed_guest(self, email='', blocked=False):
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO bookings (
                id, booking_code, student_name, created_by, start_date, end_date,
                package, selected_days, location, persons, time, fee, status,
                payment_request, owner_name, owner_phone, email, trainer_username
            ) VALUES (%s, %s, %s, %s, '2026-12-10', '2026-12-10', 'Single', 'Thursday', 'Pool', 1, '07:00 AM', 750, 'Paid', 'paid', %s, %s, %s, 'asdf')
            """,
            (self.created_booking_id, f"STP{random.randint(10000, 99999)}", f"{self.test_user} Jr", self.test_user, self.test_user, self.test_phone, email),
        )
        cur.execute(
            "INSERT INTO students (student_name, owner_name, owner_phone, skill_level, is_blocked) VALUES (%s, %s, %s, 'Beginner', %s)",
            (f"{self.test_user} Jr", self.test_user, self.test_phone, blocked),
        )
        cur.execute(
            "INSERT INTO user_activity (user_name, phone, role, current_login, id_number) VALUES (%s, %s, 'guest', CURRENT_TIMESTAMP, 'STPS8888')",
            (self.test_user, self.test_phone),
        )
        conn.commit()
        conn.close()

    def test_guest_login_link_and_page_render(self):
        home = self.client.get('/')
        self.assertEqual(home.status_code, 200)
        self.assertIn(b'/guest-forgot-details', home.data)
        self.assertIn(b'Find my Login Details?', home.data)

        page = self.client.get('/guest-forgot-details')
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'Find Login Details', page.data)

    def test_lookup_unknown_and_blocked_phone(self):
        missing = self.client.post('/api/guest/recovery/lookup', json={'phone': self.test_phone})
        self.assertEqual(missing.status_code, 404)
        self.assertFalse(missing.get_json()['found'])

        self._seed_guest(email='', blocked=True)
        blocked_res = self.client.post('/api/guest/recovery/lookup', json={'phone': self.test_phone})
        self.assertEqual(blocked_res.status_code, 403)
        self.assertIn('suspended', blocked_res.get_json()['error'].lower())

    @patch('services.email_service.send_email')
    def test_recovery_captures_new_email_after_otp_and_emails_details(self, mock_send_email):
        self._seed_guest(email='')

        # 1. Lookup succeeds without leaking username
        lookup_res = self.client.post('/api/guest/recovery/lookup', json={'phone': self.test_phone})
        self.assertEqual(lookup_res.status_code, 200)
        l_data = lookup_res.get_json()
        self.assertTrue(l_data['found'])
        self.assertFalse(l_data['has_email'])
        self.assertNotIn(self.test_user, str(l_data))

        # 2. Request OTP to new email
        otp_res = self.client.post('/api/guest/recovery/send-otp', json={
            'phone': self.test_phone,
            'email': self.test_email,
        })
        self.assertEqual(otp_res.status_code, 200)
        self.assertEqual(mock_send_email.call_count, 1)

        # Cooldown check (immediate resend returns 429)
        resend_res = self.client.post('/api/guest/recovery/send-otp', json={
            'phone': self.test_phone,
            'email': self.test_email,
        })
        self.assertEqual(resend_res.status_code, 429)

        # Verify email is NOT saved yet before OTP verification
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute("SELECT email FROM swimmer_profiles WHERE phone = %s", (self.test_phone,))
        self.assertIsNone(cur.fetchone())
        cur.execute("SELECT otp FROM password_reset_otps WHERE LOWER(email) = LOWER(%s) ORDER BY created_at DESC LIMIT 1", (self.test_email,))
        stored_otp = cur.fetchone()[0]
        conn.close()

        # 3. Wrong OTP fails
        bad_verify = self.client.post('/api/guest/recovery/verify-otp', json={
            'phone': self.test_phone,
            'email': self.test_email,
            'otp': '000000',
        })
        self.assertEqual(bad_verify.status_code, 400)

        # 4. Valid OTP succeeds, saves email in DB, and emails login details
        ok_verify = self.client.post('/api/guest/recovery/verify-otp', json={
            'phone': self.test_phone,
            'email': self.test_email,
            'otp': stored_otp,
        })
        self.assertEqual(ok_verify.status_code, 200)
        v_data = ok_verify.get_json()
        self.assertTrue(v_data['success'])
        self.assertTrue(v_data['email_saved_new'])
        self.assertEqual(v_data['login_details']['username'], ' '.join(w.capitalize() for w in self.test_user.split()))
        self.assertEqual(v_data['login_details']['phone'], self.test_phone)
        self.assertEqual(v_data['login_details']['id_number'], 'STPS8888')

        # Second send_email call should contain login details
        self.assertEqual(mock_send_email.call_count, 2)
        sent_kwargs = mock_send_email.call_args.kwargs
        self.assertEqual(sent_kwargs['to_email'], self.test_email)
        self.assertIn(self.test_phone, sent_kwargs['html_content'])

        # Verify email stored in swimmer_profiles and backfilled in bookings
        conn = get_pg_connection()
        cur = conn.cursor()
        cur.execute("SELECT email, email_verified FROM swimmer_profiles WHERE phone = %s", (self.test_phone,))
        prof_row = cur.fetchone()
        self.assertIsNotNone(prof_row)
        self.assertEqual(prof_row[0], self.test_email)
        self.assertTrue(prof_row[1])
        cur.execute("SELECT email FROM bookings WHERE id = %s", (self.created_booking_id,))
        self.assertEqual(cur.fetchone()[0], self.test_email)
        conn.close()

    @patch('services.email_service.send_email')
    def test_existing_email_prevents_mismatch_overwrite(self, mock_send_email):
        self._seed_guest(email=self.test_email)

        lookup_res = self.client.post('/api/guest/recovery/lookup', json={'phone': self.test_phone})
        self.assertEqual(lookup_res.status_code, 200)
        l_data = lookup_res.get_json()
        self.assertTrue(l_data['has_email'])
        self.assertIn('@example.com', l_data['masked_email'])

        # Attempt with different email must be blocked
        mismatch_res = self.client.post('/api/guest/recovery/send-otp', json={
            'phone': self.test_phone,
            'email': self.other_email,
        })
        self.assertEqual(mismatch_res.status_code, 400)
        self.assertIn('already linked', mismatch_res.get_json()['error'].lower())
        self.assertEqual(mock_send_email.call_count, 0)

        # Matching email succeeds
        match_res = self.client.post('/api/guest/recovery/send-otp', json={
            'phone': self.test_phone,
            'email': self.test_email,
        })
        self.assertEqual(match_res.status_code, 200)
        self.assertEqual(mock_send_email.call_count, 1)

    def test_live_phone_status_endpoint_and_ui_presence(self):
        # New number
        res_new = self.client.post('/api/guest/check-phone-status', json={'phone': self.test_phone})
        self.assertEqual(res_new.status_code, 200)
        d_new = res_new.get_json()
        self.assertEqual(d_new['status'], 'new')
        self.assertFalse(d_new['exists'])

        # Existing number
        self._seed_guest(email=self.test_email)
        res_ex = self.client.post('/api/guest/check-phone-status', json={'phone': self.test_phone})
        self.assertEqual(res_ex.status_code, 200)
        d_ex = res_ex.get_json()
        self.assertEqual(d_ex['status'], 'existing')
        self.assertTrue(d_ex['exists'])
        self.assertNotIn(self.test_user, str(d_ex))
        self.assertNotIn(self.test_email, str(d_ex))

        # Invalid number
        res_bad = self.client.post('/api/guest/check-phone-status', json={'phone': '1234567890'})
        self.assertEqual(res_bad.status_code, 400)

        # UI contains live check containers on Quick Booking (/) and /booking
        home = self.client.get('/')
        self.assertIn(b'qbPhoneStatus', home.data)
        self.assertIn(b'/api/guest/check-phone-status', home.data)

        bk_page = self.client.get('/booking')
        self.assertEqual(bk_page.status_code, 200)
        self.assertIn(b'bookingPhoneStatus', bk_page.data)
        self.assertIn(b'/api/guest/check-phone-status', bk_page.data)

    def test_unauthenticated_booking_blocks_existing_phone_but_allows_logged_in(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        future_date = (datetime.now(ZoneInfo('Asia/Kolkata')).date() + timedelta(days=3)).strftime('%Y-%m-%d')

        self._seed_guest(email=self.test_email)

        # Unauthenticated booking with existing phone is blocked cleanly
        res_unauth = self.client.post('/book', data={
            'student': f"{self.test_user} Sibling",
            'phone': self.test_phone,
            'package': 'Single',
            'date': future_date,
            'time': '08:00 AM',
            'persons': '1',
            'location': 'Pool',
            'trainer_username': 'asdf',
            'is_ajax': 'true',
        })
        self.assertEqual(res_unauth.status_code, 400)
        payload = res_unauth.get_json()
        self.assertTrue(payload.get('existing_user'))
        self.assertIn('already exists', payload.get('error', '').lower())

        # Logged-in guest booking with their own existing phone succeeds
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['user_name'] = self.test_user
            sess['phone'] = self.test_phone
            sess['id_number'] = 'STPS8888'

        res_auth = self.client.post('/book', data={
            'student': f"{self.test_user} Sibling",
            'phone': self.test_phone,
            'package': 'Single',
            'date': future_date,
            'time': '08:00 AM',
            'persons': '1',
            'location': 'Pool',
            'trainer_username': 'asdf',
            'is_ajax': 'true',
        })
        self.assertEqual(res_auth.status_code, 200)
        self.assertTrue(res_auth.get_json().get('success'))


if __name__ == '__main__':
    unittest.main()
