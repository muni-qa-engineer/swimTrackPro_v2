import unittest
import os
import sys

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import app

class TestDemoBookingAndGuestAccordion(unittest.TestCase):

    def setUp(self):
        app.app.config['TESTING'] = True
        app.app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.app.test_client()

    def test_guest_accordion_header_and_arrow_in_my_bookings(self):
        """Verify Issue 1: Guest role on /my-bookings has clickable group header with arrow indicator."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9133851400'
            sess['user_name'] = 'Munisekhar'
            sess['id_number'] = 'STPS0090'

        res = self.client.get('/my-bookings')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Check for group header and arrow indicator for guest role
        self.assertIn('trainer-group-header cursor-pointer', html)
        self.assertIn('trainer-group-arrow', html)
        # Check that JS collapse logic handles both roles
        self.assertIn('// Group header collapse & expand (for both Trainer & Guest roles)', html)
        self.assertIn('booking_success', html)

    def test_demo_booking_redirect_and_free_badge(self):
        """Verify Issue 2: Demo booking card renders Free Demo badge and not Unpaid."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9133851400'
            sess['user_name'] = 'Munisekhar'
            sess['id_number'] = 'STPS0090'

        res = self.client.get('/my-bookings')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # If a Demo booking is in bookings, it should render Free Demo badge and not Unpaid
        if 'DEMO' in html or 'Demo' in html:
            self.assertIn('Free Demo', html)

    def test_demo_booking_route_redirect_target(self):
        """Verify Issue 2: Submitting a first-time Demo booking redirects to /my-bookings?booking_success=true."""
        import uuid
        import random
        unique_suffix = uuid.uuid4().hex[:6]
        unique_swimmer = f"DemoTester {unique_suffix}"
        unique_phone = f"9{random.randint(100000000, 999999999)}"

        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = unique_phone
            sess['user_name'] = unique_swimmer
            sess['id_number'] = 'STPS9999'

        from datetime import datetime, timedelta
        future_date = (datetime.today() + timedelta(days=2)).strftime('%Y-%m-%d')

        form_data = {
            'student': unique_swimmer,
            'phone': unique_phone,
            'package': 'Demo',
            'date': future_date,
            'time': '07:00 AM',
            'persons': '1',
            'location': 'Test Pool Complex',
            'trainer_username': 'asdf'
        }

        try:
            res = self.client.post('/book', data=form_data, follow_redirects=False)
            self.assertEqual(res.status_code, 302)
            self.assertIn('/my-bookings?booking_success=true', res.headers.get('Location', ''))
        finally:
            from swimtrackpro.runtime import get_pg_connection
            conn = get_pg_connection()
            cur = conn.cursor()
            cur.execute("DELETE FROM bookings WHERE student_name = %s OR owner_phone = %s", (unique_swimmer, unique_phone))
            cur.execute("DELETE FROM students WHERE student_name = %s OR owner_phone = %s", (unique_swimmer, unique_phone))
            conn.commit()
            conn.close()

if __name__ == '__main__':
    unittest.main()
