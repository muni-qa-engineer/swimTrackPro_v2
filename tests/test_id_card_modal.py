import unittest
import os
import sys

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import app

class TestIdCardModalEnhancements(unittest.TestCase):

    def setUp(self):
        app.app.config['TESTING'] = True
        app.app.config['WTF_CSRF_ENABLED'] = False
        self.client = app.app.test_client()

    def test_api_my_id_card_swimmer(self):
        """Verify /api/my_id_card returns complete swimmer profile info."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9886641631'
            sess['user_name'] = 'Devansh'
            sess['id_number'] = 'STPS0088'

        res = self.client.get('/api/my_id_card')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn('name', data)
        self.assertIn('id_number', data)
        self.assertEqual(data['id_number'], 'STPS0088')
        self.assertIn('phone', data)
        self.assertIn('role', data)
        self.assertIn('role_type', data)

    def test_api_my_id_card_trainer(self):
        """Verify /api/my_id_card returns complete trainer info."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'trainer'
            sess['trainer_username'] = 'asdf'
            sess['user_name'] = 'Munisekhar'
            sess['id_number'] = 'STPA0001'

        res = self.client.get('/api/my_id_card')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['name'], 'Munisekhar')
        self.assertEqual(data['id_number'], 'STPA0001')
        self.assertIn('title', data)
        self.assertIn('phone', data)

    def test_public_verify_id_route(self):
        """Verify public QR verification route /verify_id returns 200 with credential card."""
        res = self.client.get('/verify_id?id=STPS0088')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('Official Credential Verified', html)
        self.assertIn('STPS0088', html)
        self.assertIn('SwimTrackPro Aquatic Systems', html)

    def test_id_card_modal_elements_in_base_page(self):
        """Verify ID card modal markup in rendered page."""
        with self.client.session_transaction() as sess:
            sess['role'] = 'guest'
            sess['phone'] = '9886641631'
            sess['user_name'] = 'Devansh'
            sess['id_number'] = 'STPS0088'

        res = self.client.get('/profile')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        # Check essential modal elements
        self.assertIn('idCardModal', html)
        self.assertIn('idCardFlipContainer', html)
        self.assertIn('idCardFlipper', html)
        self.assertIn('idCardFrontFace', html)
        self.assertIn('idCardBackFace', html)
        self.assertIn('downloadIdCardBtn', html)
        self.assertIn('toggleCardFlip', html)
        self.assertIn('flipCardTo', html)
        self.assertIn('downloadIdCardImage', html)
        self.assertIn('printIdCard', html)
        self.assertIn('copyIdNumber', html)
        self.assertIn('showMyIdCard', html)

if __name__ == '__main__':
    unittest.main()
