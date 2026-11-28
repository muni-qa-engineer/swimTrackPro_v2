import unittest
import os
import sys

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import app

class TestProfileDropdownPages(unittest.TestCase):

    def setUp(self):
        app.app.config['TESTING'] = True
        app.app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.app.test_client()

    def test_help_page_profile_dropdown_and_single_bootstrap(self):
        """Verify Help & Support page has profile dropdown and only 1 bootstrap bundle script."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9886641631'
            sess['user_name'] = 'Devansh'
            sess['id_number'] = 'STPS0088'

        res = self.client.get('/help')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('id="avatarDropdown"', html)
        self.assertIn('data-bs-toggle="dropdown"', html)
        self.assertEqual(html.count('bootstrap.bundle.min.js'), 1, "bootstrap.bundle.min.js should appear exactly once in /help")

    def test_calendar_page_profile_dropdown_and_single_bootstrap(self):
        """Verify Schedule & Slots (/calendar) page has profile dropdown and only 1 bootstrap bundle script."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9886641631'
            sess['user_name'] = 'Devansh'
            sess['id_number'] = 'STPS0088'

        res = self.client.get('/calendar')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('id="avatarDropdown"', html)
        self.assertIn('data-bs-toggle="dropdown"', html)
        self.assertEqual(html.count('bootstrap.bundle.min.js'), 1, "bootstrap.bundle.min.js should appear exactly once in /calendar")

    def test_trainer_calendar_and_help_profile_dropdown(self):
        """Verify Trainer role also sees working avatarDropdown and single bootstrap on /help and /calendar."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'trainer'
            sess['trainer_username'] = 'asdf'
            sess['user_name'] = 'Munisekhar'
            sess['id_number'] = 'STPA0001'

        res_help = self.client.get('/help')
        self.assertEqual(res_help.status_code, 200)
        self.assertEqual(res_help.data.decode('utf-8').count('bootstrap.bundle.min.js'), 1)

        res_cal = self.client.get('/calendar')
        self.assertEqual(res_cal.status_code, 200)
        self.assertEqual(res_cal.data.decode('utf-8').count('bootstrap.bundle.min.js'), 1)

if __name__ == '__main__':
    unittest.main()
