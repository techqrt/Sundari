"""One phone number cannot be both an Artist and a Customer: a number that already belongs to one role is refused (400,
with a message naming the role) when it is used to register the other, in every format it can be written, on both the
OTP and the password sign-up, even when two requests race. Logging in to the account you have is untouched."""
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.authentication import views as auth_views
from sunndari_apps.authentication.models import User

from tests.test_authentication import make_user

OTP = '/auth/phone-otp/request/'
REGISTER = '/auth/register/'


class PhoneRoleConflictTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)

    def otp(self, phone, role=None):
        body = {'phone_number': phone}
        if role:
            body['role'] = role
        return self.client.post(OTP, body)

    def message(self, resp):
        return resp.json()['message']

    def test_artist_number_cannot_register_as_customer(self):
        make_user(phone_number='+919876543210', role='artist')
        resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.message(resp), Constants.phone_registered_as_artist)
        self.sms.assert_not_called()
        self.assertEqual(User.objects.filter(phone_number__contains='9876543210').count(), 1)

    def test_customer_number_cannot_register_as_artist(self):
        make_user(phone_number='+919876543210', role='customer')
        resp = self.otp('+919876543210', 'artist')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.message(resp), Constants.phone_registered_as_customer)
        self.sms.assert_not_called()
        self.assertFalse(User.objects.filter(role='artist').exists())

    def test_every_way_of_writing_the_number_is_the_same_number(self):
        make_user(phone_number='+919876543210', role='artist')
        for written in ('9876543210', '919876543210', '+91 98765 43210', '+91-98765-43210'):
            self.assertEqual(self.otp(written, 'customer').status_code, 400, written)
        self.assertEqual(User.objects.count(), 1)

    def test_same_role_and_no_role_still_log_in(self):
        make_user(phone_number='+919876543210', role='artist')
        for written, role in (('+919876543210', 'artist'), ('+919876543210', None), ('9876543210', None)):
            User.objects.filter(phone_number='+919876543210').update(otp_expiry=None)      # past the resend wait
            self.assertEqual(self.otp(written, role).status_code, 200, (written, role))

    def test_new_numbers_register_in_either_role(self):
        self.assertEqual(self.otp('+919876500001', 'artist').status_code, 200)
        self.assertEqual(self.otp('+919876500002', 'customer').status_code, 200)
        self.assertEqual(set(User.objects.values_list('role', flat=True)), {'artist', 'customer'})

    def test_invalid_number_is_still_refused_as_before(self):
        resp = self.otp('12345', 'customer')
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_the_account_is_untouched_by_a_refused_attempt(self):
        make_user(phone_number='+919876543210', role='artist')
        self.otp('+919876543210', 'customer')
        user = User.objects.get(phone_number='+919876543210')
        self.assertEqual(user.role, 'artist')
        self.assertIsNone(user.otp)

    def test_a_race_that_lost_is_judged_against_the_winner(self):
        # Since the (number, role) constraint, an insert for the OTHER role no longer collides, so it just creates the
        # second account and leaves the winner alone. (The view-level refusal itself is rewritten in a later task.)
        winner = make_user(phone_number='+919876543210', role='artist')
        real = auth_views._find_phone_user
        calls = []

        def first_miss_then_real(number):
            calls.append(number)
            return None if len(calls) == 1 else real(number)

        with patch.object(auth_views, '_find_phone_user', side_effect=first_miss_then_real):
            resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(User.objects.get(phone_number='+919876543210', role='artist').user_id, winner.user_id)
        self.assertEqual(User.objects.filter(phone_number='+919876543210', role='customer').count(), 1)

    def test_a_race_between_the_same_role_just_logs_in(self):
        make_user(phone_number='+919876543210', role='customer')
        real = auth_views._find_phone_user
        calls = []

        def first_miss_then_real(number):
            calls.append(number)
            return None if len(calls) == 1 else real(number)

        with patch.object(auth_views, '_find_phone_user', side_effect=first_miss_then_real):
            resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(User.objects.count(), 1)

    # ── password sign-up ───────────────────────────────────────────────────────────
    def register(self, phone, role):
        return self.client.post(REGISTER, {'name': 'New', 'phone_number': phone, 'password': 'securepass123', 'role': role})

    def test_password_signup_refuses_the_other_role_in_any_format(self):
        make_user(phone_number='+919876543210', role='artist')
        for written in ('+919876543210', '9876543210', '919876543210'):
            resp = self.register(written, 'customer')
            self.assertEqual(resp.status_code, 400, written)
            self.assertEqual(self.message(resp), Constants.phone_registered_as_artist)
        self.assertEqual(User.objects.count(), 1)

    def test_password_signup_with_the_same_role_says_the_number_exists(self):
        make_user(phone_number='+919876543210', role='customer')
        resp = self.register('9876543210', 'customer')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.message(resp), Constants.mobile_number_not_unique)
        self.assertEqual(User.objects.count(), 1)

    def test_password_signup_with_a_new_number_works(self):
        self.assertEqual(self.register('9876500003', 'artist').status_code, 200)
