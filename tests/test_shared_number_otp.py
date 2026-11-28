"""T2 of the shared-number work: on the phone OTP path one number holds an Artist account and a Customer account that
stay completely separate. Each role gets its own code, its own lockout, its own session and its own deleted/returned state.
A request that does not say which role it means is only accepted while the number has a single account."""
from datetime import timedelta
from unittest.mock import patch

import jwt
from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User

REQUEST = '/auth/phone-otp/request/'
VERIFY = '/auth/phone-otp/verify/'
PHONE = '+919876543210'


class SharedNumberOtpTest(TestCase):

    def setUp(self):
        self.client = APIClient()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)

    # ── helpers ──────────────────────────────────────────────────────────────────────────────────
    def request_code(self, role=None, phone=PHONE):
        body = {'phone_number': phone}
        if role:
            body['role'] = role
        return self.client.post(REQUEST, body)

    def account(self, role):
        return User.objects.get(phone_number=PHONE, role=role)

    def verify(self, role=None, otp=None, phone=PHONE, **extra):
        if otp is None:
            otp = self.account(role).otp
        body = {'phone_number': phone, 'otp': str(otp), **extra}
        if role:
            body['role'] = role
        return self.client.post(VERIFY, body)

    def sign_in(self, role, **extra):
        """Register-or-login the way the apps do: ask for a code, read it, verify it."""
        User.objects.filter(phone_number=PHONE, role=role).update(otp_expiry=None)          # past the resend wait
        self.assertEqual(self.request_code(role).status_code, 200)
        resp = self.verify(role, **extra)
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()['data']

    def bearer(self, token):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client

    # ── both roles, one number ───────────────────────────────────────────────────────────────────
    def test_the_same_number_signs_up_as_artist_and_as_customer(self):
        artist, customer = self.sign_in('artist'), self.sign_in('customer')
        self.assertNotEqual(artist['user_id'], customer['user_id'])
        self.assertEqual((artist['role'], customer['role']), ('artist', 'customer'))
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 2)
        self.assertTrue(ArtistProfile.objects.filter(user_id=artist['user_id']).exists())
        self.assertFalse(ArtistProfile.objects.filter(user_id=customer['user_id']).exists())

    def test_each_session_is_its_own_and_survives_the_other_role_signing_in(self):
        artist = self.sign_in('artist')
        customer = self.sign_in('customer')
        for data, role in ((artist, 'artist'), (customer, 'customer')):
            claims = jwt.decode(data['access_token'], settings.SECRET_KEY, algorithms=['HS256'])
            self.assertEqual((claims['user_id'], claims['role']), (data['user_id'], role))
        self.assertEqual(self.bearer(artist['access_token']).get('/artists/profile/get/').status_code, 200)
        self.sign_in('customer')                                         # a second customer login rotates only that session
        self.assertEqual(self.bearer(artist['access_token']).get('/artists/profile/get/').status_code, 200)
        self.assertNotEqual(self.account('artist').access_token, self.account('customer').access_token)

    def test_a_customer_token_is_not_an_artist_session(self):
        self.sign_in('artist')
        customer = self.sign_in('customer')
        resp = self.bearer(customer['access_token']).get('/artists/profile/get/')
        self.assertNotEqual(resp.status_code, 200)

    def test_asking_for_a_code_in_one_role_never_touches_the_other_roles_code(self):
        self.request_code('artist')
        artist_code, artist_expiry = self.account('artist').otp, self.account('artist').otp_expiry
        self.assertEqual(self.sms.call_count, 1)
        self.request_code('customer')
        self.assertEqual(self.sms.call_count, 2)
        artist = self.account('artist')
        self.assertEqual((artist.otp, artist.otp_expiry), (artist_code, artist_expiry))
        self.assertIsNotNone(self.account('customer').otp)

    def test_a_code_made_for_one_role_does_not_sign_in_the_other(self):
        self.request_code('artist')
        self.request_code('customer')
        artist_code = self.account('artist').otp
        User.objects.filter(phone_number=PHONE, role='customer').update(otp=111111 if artist_code != 111111 else 222222)
        resp = self.verify('customer', otp=artist_code)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.otp_invalid)
        self.assertNotIn('access_token', str(resp.json()))
        self.assertEqual(self.account('artist').otp_attempts, 0)         # the wrong try is counted against the customer only
        self.assertEqual(self.account('customer').otp_attempts, 1)
        self.assertEqual(self.verify('artist', otp=artist_code).status_code, 200)

    def test_a_lockout_on_one_role_leaves_the_other_working(self):
        self.request_code('artist')
        self.request_code('customer')
        wrong = 111111 if self.account('customer').otp != 111111 else 222222
        for _ in range(5):
            self.assertEqual(self.verify('customer', otp=wrong).status_code, 400)
        self.assertEqual(self.verify('customer', otp=self.account('customer').otp).status_code, 403)
        self.assertEqual(self.verify('artist').status_code, 200)

    def test_a_wrong_code_signs_nobody_in_and_a_used_code_cannot_be_replayed(self):
        self.request_code('customer')
        code = self.account('customer').otp
        wrong = 111111 if code != 111111 else 222222
        self.assertEqual(self.verify('customer', otp=wrong).status_code, 400)
        self.assertEqual(self.verify('customer', otp=code).status_code, 200)
        self.assertIsNone(self.account('customer').otp)
        self.assertEqual(self.verify('customer', otp=code).status_code, 400)

    def test_the_device_tokens_stay_with_their_own_account(self):
        self.sign_in('artist', fcm_token='device-artist-app')
        self.sign_in('customer', fcm_token='device-customer-app')
        self.assertEqual(self.account('artist').fcm_token, 'device-artist-app')
        self.assertEqual(self.account('customer').fcm_token, 'device-customer-app')
        self.sign_in('artist', fcm_token='device-artist-app-2')           # a refreshed token on one app
        self.assertEqual(self.account('artist').fcm_token, 'device-artist-app-2')
        self.assertEqual(self.account('customer').fcm_token, 'device-customer-app')

    # ── a request that does not say which role ───────────────────────────────────────────────────
    def test_without_a_role_a_number_with_two_accounts_must_say_which(self):
        self.sign_in('artist')
        self.sign_in('customer')
        sent = self.sms.call_count
        for account in User.objects.filter(phone_number=PHONE):
            User.objects.filter(user_id=account.user_id).update(otp=555555, otp_expiry=timezone.now() + timedelta(minutes=5))
        resp = self.request_code()
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.phone_role_required)
        self.assertEqual(self.sms.call_count, sent)
        resp = self.verify(otp=555555)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['message'], Constants.phone_role_required)
        self.assertNotIn('access_token', str(resp.json()))

    def test_without_a_role_a_number_with_one_account_still_works(self):
        for role in ('artist', 'customer'):
            User.objects.filter(phone_number=PHONE).delete()
            self.sign_in(role)
            User.objects.filter(phone_number=PHONE).update(otp_expiry=None)
            self.assertEqual(self.request_code().status_code, 200, role)
            resp = self.verify(otp=User.objects.get(phone_number=PHONE).otp)
            self.assertEqual(resp.status_code, 200, role)
            self.assertEqual(resp.json()['data']['role'], role)

    def test_a_role_with_no_account_on_the_number_is_not_found_on_verify(self):
        self.sign_in('artist')
        resp = self.verify('customer', otp=123456)
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 1)

    def test_an_unknown_number_without_a_role_is_still_not_found(self):
        self.assertEqual(self.request_code(phone='+919000000009').status_code, 404)
        self.assertEqual(self.sms.call_count, 0)

    def test_an_invalid_role_is_rejected(self):
        self.assertEqual(self.request_code('admin').status_code, 400)
        self.assertFalse(User.objects.filter(role='admin', phone_number=PHONE).exists())

    # ── number formats ───────────────────────────────────────────────────────────────────────────
    def test_the_roles_are_matched_across_every_way_of_writing_the_number(self):
        User.objects.create(phone_number='9876543210', role='artist')                      # an old account, plain 10 digits
        for written in ('+919876543210', '919876543210', '+91 98765 43210'):
            User.objects.filter(role='artist').update(otp_expiry=None)
            self.assertEqual(self.request_code('artist', phone=written).status_code, 200, written)
            self.assertEqual(User.objects.filter(role='artist').count(), 1, written)
        self.assertEqual(self.request_code('customer', phone='9876543210').status_code, 200)
        self.assertEqual(User.objects.filter(role='customer').count(), 1)
        again = self.request_code('customer', phone='+919876543210')       # same customer, another spelling, right away
        self.assertEqual(again.status_code, 400)
        self.assertEqual(again.json()['message'], Constants.contact_change_wait)    # the resend wait, not a new account
        self.assertEqual(User.objects.filter(role='customer').count(), 1)

    # ── deleted and returned accounts ────────────────────────────────────────────────────────────
    def test_deleting_one_account_leaves_the_other_working_and_it_can_come_back_alone(self):
        artist, customer = self.sign_in('artist'), self.sign_in('customer')
        User.objects.filter(user_id=artist['user_id']).update(
            is_active=False, self_deactivated_at=timezone.now(), access_token='', refresh_token='')
        self.assertEqual(self.bearer(customer['access_token']).get(f"/users/profile/get/?user_id={customer['user_id']}").status_code, 200)
        self.assertTrue(self.account('customer').is_active)
        self.sign_in('customer')                                           # the customer signs in as usual
        self.assertFalse(self.account('artist').is_active)
        back = self.sign_in('artist')                                      # only the artist's own code brings the artist back
        self.assertEqual(back['user_id'], artist['user_id'])
        self.assertTrue(self.account('artist').is_active)

    def test_an_admin_switched_off_account_in_one_role_stays_off_and_the_other_is_unaffected(self):
        self.sign_in('artist')
        self.sign_in('customer')
        User.objects.filter(phone_number=PHONE, role='artist').update(is_active=False)      # no marker: an admin did this
        sent = self.sms.call_count
        User.objects.filter(role='artist').update(otp_expiry=None)
        self.assertEqual(self.request_code('artist').status_code, 200)
        self.assertEqual(self.sms.call_count, sent)                        # no code is sent for it
        self.sign_in('customer')
        self.assertFalse(self.account('artist').is_active)

    def test_a_deleted_account_does_not_block_the_same_number_registering_in_its_own_role_again(self):
        artist = self.sign_in('artist')
        User.objects.filter(user_id=artist['user_id']).update(is_active=False, self_deactivated_at=timezone.now())
        again = self.sign_in('artist')
        self.assertEqual(again['user_id'], artist['user_id'])             # the same account returns, not a second one
        self.assertEqual(User.objects.filter(phone_number=PHONE, role='artist').count(), 1)

    def test_a_lost_race_with_both_roles_present_gives_the_code_to_the_requested_role(self):
        from sunndari_apps.authentication import views as auth_views
        artist = User.objects.create(phone_number=PHONE, role='artist')
        customer = User.objects.create(phone_number=PHONE, role='customer')
        real = auth_views._resolve_phone_account
        calls = []

        def first_miss_then_real(number, role=None):
            calls.append(number)
            return (None, False) if len(calls) == 1 else real(number, role)

        with patch.object(auth_views, '_resolve_phone_account', side_effect=first_miss_then_real):
            self.assertEqual(self.request_code('customer').status_code, 200)
        self.assertIsNone(User.objects.get(user_id=artist.user_id).otp)         # the older artist account got nothing
        self.assertIsNotNone(User.objects.get(user_id=customer.user_id).otp)
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 2)
