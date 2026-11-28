"""T3 of the shared-number work: password sign-up, login, forgot-password and reset-password with one number holding an Artist
and a Customer account. Each role signs up, logs in and resets its own password independently; a request that does not say
which role it means is only accepted while the number has a single account. An email still belongs to one account."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication import views as auth_views
from sunndari_apps.authentication.models import User

REGISTER = '/auth/register/'
LOGIN = '/auth/login/'
FORGOT = '/auth/forgot-password/'
RESET = '/auth/reset-password/'
PHONE = '+919876543210'
ARTIST_PASSWORD = 'Str0ng!Pass#9'
CUSTOMER_PASSWORD = 'An0ther!Pass#7'
NEW_PASSWORD = 'Fresh!Pass#42x'


class SharedNumberPasswordTest(TestCase):

    def setUp(self):
        self.client = APIClient()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)

    # ── helpers ──────────────────────────────────────────────────────────────────────────────────
    def register(self, role, password=None, phone=PHONE, **extra):
        body = {'name': f'{role} user', 'phone_number': phone, 'role': role, **extra,
                'password': password or (ARTIST_PASSWORD if role == 'artist' else CUSTOMER_PASSWORD)}
        return self.client.post(REGISTER, body)

    def both(self):
        self.assertEqual(self.register('artist').status_code, 200)
        self.assertEqual(self.register('customer').status_code, 200)

    def account(self, role):
        return User.objects.get(phone_number=PHONE, role=role)

    def login(self, password, role=None, username=PHONE):
        body = {'username': username, 'password': password}
        if role:
            body['role'] = role
        return self.client.post(LOGIN, body)

    def forgot(self, role=None, username=PHONE):
        body = {'username': username}
        if role:
            body['role'] = role
        return self.client.post(FORGOT, body)

    def reset(self, otp, role=None, username=PHONE, password=NEW_PASSWORD):
        body = {'username': username, 'otp': str(otp), 'new_password': password}
        if role:
            body['role'] = role
        return self.client.post(RESET, body)

    def plant_code(self, role, code=654321):
        User.objects.filter(phone_number=PHONE, role=role).update(otp=code, otp_expiry=timezone.now() + timedelta(minutes=5))
        return code

    # ── sign-up ──────────────────────────────────────────────────────────────────────────────────
    def test_one_number_signs_up_as_artist_and_as_customer_with_separate_accounts(self):
        artist = self.register('artist', fcm_token='device-artist').json()['data']
        customer = self.register('customer', fcm_token='device-customer').json()['data']
        self.assertNotEqual(artist['user_id'], customer['user_id'])
        self.assertEqual((artist['role'], customer['role']), ('artist', 'customer'))
        self.assertTrue(ArtistProfile.objects.filter(user_id=artist['user_id']).exists())
        self.assertFalse(ArtistProfile.objects.filter(user_id=customer['user_id']).exists())
        self.assertEqual(self.account('artist').fcm_token, 'device-artist')
        self.assertEqual(self.account('customer').fcm_token, 'device-customer')
        self.assertNotEqual(self.account('artist').password, self.account('customer').password)

    def test_the_same_role_cannot_sign_up_twice_in_any_format(self):
        self.register('artist')
        for written in (PHONE, '9876543210', '919876543210', '+91 98765 43210'):
            resp = self.register('artist', phone=written)
            self.assertEqual(resp.status_code, 400, written)
            self.assertEqual(resp.json()['message'], Constants.mobile_number_not_unique)
        self.assertEqual(User.objects.filter(role='artist').count(), 1)
        self.register('customer')
        self.assertEqual(self.register('customer', phone='9876543210').status_code, 400)
        self.assertEqual(User.objects.filter(phone_number__endswith='9876543210').count(), 2)

    def test_a_sign_up_that_loses_a_race_for_the_same_role_is_a_clean_refusal(self):
        self.register('artist')
        real = auth_views._find_phone_user
        calls = []

        def first_miss_then_real(number, role=None):
            calls.append(number)
            return None if len(calls) == 1 else real(number, role)

        with patch.object(auth_views, '_find_phone_user', side_effect=first_miss_then_real):
            resp = self.register('artist')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.mobile_number_not_unique)
        self.assertEqual(User.objects.filter(role='artist').count(), 1)

    def test_the_email_still_belongs_to_one_account(self):
        self.assertEqual(self.register('artist', email='same@example.com').status_code, 200)
        resp = self.register('customer', email='same@example.com')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.email_not_unique)
        self.assertFalse(User.objects.filter(phone_number=PHONE, role='customer').exists())

    # ── login ────────────────────────────────────────────────────────────────────────────────────
    def test_each_role_logs_in_with_its_own_password_and_gets_its_own_account(self):
        self.both()
        artist = self.login(ARTIST_PASSWORD, 'artist')
        customer = self.login(CUSTOMER_PASSWORD, 'customer')
        self.assertEqual((artist.status_code, customer.status_code), (200, 200))
        self.assertEqual(artist.json()['data']['user_id'], self.account('artist').user_id)
        self.assertEqual(customer.json()['data']['user_id'], self.account('customer').user_id)
        self.assertEqual(customer.json()['data']['role'], 'customer')

    def test_one_roles_password_does_not_open_the_other_roles_account(self):
        self.both()
        for role, other_password in (('artist', CUSTOMER_PASSWORD), ('customer', ARTIST_PASSWORD)):
            resp = self.login(other_password, role)
            self.assertEqual(resp.status_code, 401, role)
            self.assertNotIn('access_token', str(resp.json()))

    def test_a_login_for_one_role_does_not_end_the_other_roles_session(self):
        self.both()
        artist = self.login(ARTIST_PASSWORD, 'artist').json()['data']
        self.login(CUSTOMER_PASSWORD, 'customer')
        self.login(CUSTOMER_PASSWORD, 'customer')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {artist['access_token']}")
        self.assertEqual(client.get('/artists/profile/get/').status_code, 200)

    def test_without_a_role_a_number_with_two_accounts_must_say_which(self):
        self.both()
        for password in (ARTIST_PASSWORD, CUSTOMER_PASSWORD):
            resp = self.login(password)
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.json()['message'], Constants.phone_role_required)
            self.assertNotIn('access_token', str(resp.json()))

    def test_without_a_role_a_number_with_one_account_still_logs_in(self):
        self.register('customer')
        resp = self.login(CUSTOMER_PASSWORD)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['role'], 'customer')

    def test_a_role_the_number_has_no_account_in_is_a_failed_login(self):
        self.register('customer')
        resp = self.login(CUSTOMER_PASSWORD, 'artist')
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()['message'], Constants.auth_error)

    def test_an_email_login_is_unchanged_and_a_wrong_role_on_it_fails(self):
        self.register('artist', email='asha@example.com')
        for role in (None, 'artist'):
            self.assertEqual(self.login(ARTIST_PASSWORD, role, username='asha@example.com').status_code, 200, role)
        resp = self.login(ARTIST_PASSWORD, 'customer', username='asha@example.com')
        self.assertEqual(resp.status_code, 401)
        self.assertNotIn('access_token', str(resp.json()))

    def test_an_account_an_admin_switched_off_in_one_role_stays_off_and_the_other_works(self):
        self.both()
        User.objects.filter(phone_number=PHONE, role='artist').update(is_active=False)
        self.assertEqual(self.login(ARTIST_PASSWORD, 'artist').status_code, 403)
        self.assertEqual(self.login(CUSTOMER_PASSWORD, 'customer').status_code, 200)

    # ── forgot password ──────────────────────────────────────────────────────────────────────────
    def test_forgot_password_sends_the_code_to_the_named_role_only(self):
        self.both()
        resp = self.forgot('customer')
        self.assertEqual(resp.status_code, 200)
        self.sms.assert_called_once()
        self.assertIsNotNone(self.account('customer').otp)
        self.assertIsNone(self.account('artist').otp)

    def test_forgot_password_without_a_role_on_two_accounts_asks_which(self):
        self.both()
        resp = self.forgot()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.phone_role_required)
        self.sms.assert_not_called()
        self.assertIsNone(self.account('artist').otp)
        self.assertIsNone(self.account('customer').otp)

    def test_forgot_password_on_a_single_account_needs_no_role(self):
        self.register('artist')
        self.assertEqual(self.forgot().status_code, 200)
        self.sms.assert_called_once()
        self.assertIsNotNone(self.account('artist').otp)

    def test_forgot_password_still_does_not_reveal_which_accounts_exist(self):
        self.register('artist')
        known = self.forgot('artist').json()
        for body in (self.forgot('customer'), self.forgot(username='+919000000009', role='artist')):
            self.assertEqual(body.status_code, 200)
            self.assertEqual(body.json()['message'], known['message'])
        self.assertEqual(self.sms.call_count, 1)                           # only the account that exists got a code

    # ── reset password ───────────────────────────────────────────────────────────────────────────
    def test_resetting_one_roles_password_leaves_the_other_role_alone(self):
        self.both()
        customer_session = self.login(CUSTOMER_PASSWORD, 'customer').json()['data']
        artist_session = self.login(ARTIST_PASSWORD, 'artist').json()['data']
        artist_hash = self.account('artist').password
        code = self.plant_code('customer')
        resp = self.reset(code, 'customer')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()['message'], Constants.password_reset_success)
        self.assertEqual(self.login(NEW_PASSWORD, 'customer').status_code, 200)
        self.assertEqual(self.login(CUSTOMER_PASSWORD, 'customer').status_code, 401)
        self.assertEqual(self.account('artist').password, artist_hash)
        self.assertEqual(self.account('artist').access_token, artist_session['access_token'])
        self.assertNotEqual(self.account('customer').access_token, customer_session['access_token'])
        self.assertEqual(self.login(ARTIST_PASSWORD, 'artist').status_code, 200)

    def test_a_reset_code_made_for_one_role_does_not_reset_the_other(self):
        self.both()
        code = self.plant_code('artist')
        resp = self.reset(code, 'customer')                                # the customer has no code at all
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.otp_invalid)
        self.assertEqual(self.login(CUSTOMER_PASSWORD, 'customer').status_code, 200)
        self.assertEqual(self.login(ARTIST_PASSWORD, 'artist').status_code, 200)
        self.assertEqual(self.account('customer').otp_attempts, 1)
        self.assertEqual(self.account('artist').otp_attempts, 0)

    def test_reset_without_a_role_on_two_accounts_asks_which_and_changes_nothing(self):
        self.both()
        code = self.plant_code('customer')
        self.plant_code('artist', code)
        resp = self.reset(code)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.phone_role_required)
        self.assertEqual(self.login(CUSTOMER_PASSWORD, 'customer').status_code, 200)
        self.assertEqual(self.login(ARTIST_PASSWORD, 'artist').status_code, 200)

    def test_reset_on_a_single_account_needs_no_role_and_the_code_works_once(self):
        self.register('artist')
        code = self.plant_code('artist')
        self.assertEqual(self.reset(code).status_code, 200)
        self.assertIsNone(self.account('artist').otp)
        self.assertEqual(self.reset(code).status_code, 400)

    def test_a_lockout_from_wrong_reset_codes_on_one_role_leaves_the_other_working(self):
        self.both()
        good = self.plant_code('artist')
        self.plant_code('customer', 111111)
        for _ in range(5):
            self.assertEqual(self.reset(222222, 'customer').status_code, 400)
        self.assertEqual(self.reset(111111, 'customer').status_code, 403)
        self.assertEqual(self.reset(good, 'artist').status_code, 200)
