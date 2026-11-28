"""Phone sign-up and the roles. One number may hold an Artist and a Customer account, on both the OTP and the password
sign-up: the other role simply gets its own account, in every format the number can be written. Within one role the number
is still taken once. Logging in to the account you have is untouched."""
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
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

    def test_an_artist_number_registers_a_separate_customer_account(self):
        artist = make_user(phone_number='+919876543210', role='artist')
        resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 200)
        self.sms.assert_called_once()
        customer = User.objects.get(phone_number='+919876543210', role='customer')
        self.assertNotEqual(customer.user_id, artist.user_id)
        self.assertIsNone(User.objects.get(user_id=artist.user_id).otp)      # the code went to the customer account only

    def test_a_customer_number_registers_a_separate_artist_account(self):
        customer = make_user(phone_number='+919876543210', role='customer')
        self.assertEqual(self.otp('+919876543210', 'artist').status_code, 200)
        artist = User.objects.get(phone_number='+919876543210', role='artist')
        self.assertNotEqual(artist.user_id, customer.user_id)
        self.assertTrue(ArtistProfile.objects.filter(user_id=artist.user_id).exists())
        self.assertIsNone(User.objects.get(user_id=customer.user_id).otp)

    def test_every_way_of_writing_the_number_is_the_same_number_within_a_role(self):
        make_user(phone_number='+919876543210', role='artist')
        for written in ('9876543210', '919876543210', '+91 98765 43210', '+91-98765-43210'):
            User.objects.filter(phone_number='+919876543210').update(otp_expiry=None)
            self.assertEqual(self.otp(written, 'artist').status_code, 200, written)
        self.assertEqual(User.objects.filter(role='artist').count(), 1)        # still one artist, however it was written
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

    def test_the_other_roles_account_is_untouched_by_a_new_registration(self):
        make_user(phone_number='+919876543210', role='artist', name='Asha')
        self.otp('+919876543210', 'customer')
        artist = User.objects.get(phone_number='+919876543210', role='artist')
        self.assertEqual((artist.name, artist.is_active), ('Asha', True))
        self.assertIsNone(artist.otp)

    def test_a_race_that_lost_is_judged_against_the_winner_in_the_same_role(self):
        # The lookup misses (another request is creating the account right now), the insert then collides on the
        # (number, role) constraint, and the request carries on with the account that won.
        winner = make_user(phone_number='+919876543210', role='customer')
        real = auth_views._resolve_phone_account
        calls = []

        def first_miss_then_real(number, role=None):
            calls.append(number)
            return (None, False) if len(calls) == 1 else real(number, role)

        with patch.object(auth_views, '_resolve_phone_account', side_effect=first_miss_then_real):
            resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(User.objects.count(), 1)
        self.assertIsNotNone(User.objects.get(user_id=winner.user_id).otp)

    def test_a_race_for_the_other_role_does_not_collide(self):
        winner = make_user(phone_number='+919876543210', role='artist')
        real = auth_views._resolve_phone_account
        calls = []

        def first_miss_then_real(number, role=None):
            calls.append(number)
            return (None, False) if len(calls) == 1 else real(number, role)

        with patch.object(auth_views, '_resolve_phone_account', side_effect=first_miss_then_real):
            resp = self.otp('+919876543210', 'customer')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(User.objects.get(phone_number='+919876543210', role='artist').user_id, winner.user_id)
        self.assertEqual(User.objects.filter(phone_number='+919876543210', role='customer').count(), 1)

    # ── password sign-up ───────────────────────────────────────────────────────────
    def register(self, phone, role):
        return self.client.post(REGISTER, {'name': 'New', 'phone_number': phone, 'password': 'securepass123', 'role': role})

    def test_password_signup_gives_the_other_role_its_own_account(self):
        artist = make_user(phone_number='+919876543210', role='artist')
        resp = self.register('9876543210', 'customer')
        self.assertEqual(resp.status_code, 200, resp.content)
        customer = User.objects.get(phone_number='9876543210', role='customer')
        self.assertNotEqual(customer.user_id, artist.user_id)
        self.assertEqual(User.objects.get(user_id=artist.user_id).role, 'artist')
        self.assertEqual(User.objects.count(), 2)

    def test_password_signup_in_the_same_role_is_refused_in_any_format(self):
        make_user(phone_number='+919876543210', role='artist')
        for written in ('+919876543210', '9876543210', '919876543210'):
            resp = self.register(written, 'artist')
            self.assertEqual(resp.status_code, 400, written)
            self.assertEqual(self.message(resp), Constants.mobile_number_not_unique)
        self.assertEqual(User.objects.count(), 1)

    def test_password_signup_with_the_same_role_says_the_number_exists(self):
        make_user(phone_number='+919876543210', role='customer')
        resp = self.register('9876543210', 'customer')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.message(resp), Constants.mobile_number_not_unique)
        self.assertEqual(User.objects.count(), 1)

    def test_password_signup_with_a_new_number_works(self):
        self.assertEqual(self.register('9876500003', 'artist').status_code, 200)
