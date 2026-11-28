"""An artist who deleted their own account comes back, as the same artist, by proving the phone number again through the
normal OTP flow. Nothing is copied or created: same user row, same artist row, profile and history untouched, approval and
fee as they were, bookings still OFF. Only a deleted artist qualifies: an account an admin switched off, a customer
number, a wrong or stale code, or a login without the artist role never reactivates anything."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.artists.models.pricing_package import PricingPackage
from sunndari_apps.customers.models import Booking
from tests.test_failure_modes import GatewayFixture

OTP = '/auth/phone-otp/request/'
VERIFY = '/auth/phone-otp/verify/'
DELETE = '/artists/account/delete/'
PHONE = '+919200000001'                                     # the artist of GatewayFixture


class ArtistReactivationTest(GatewayFixture, TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)
        self.anon = APIClient()
        self.user_id, self.artist_id = self.profile.user_id, self.profile.artist_id

    # ── helpers ──────────────────────────────────────────────────────────────────────────────────
    def delete_account(self):
        resp = self.artist_client.delete(f'{DELETE}?user_id={self.user_id}')
        self.assertEqual(resp.status_code, 200, resp.content)

    def user(self):
        return User.objects.get(user_id=self.user_id)

    def request_code(self, phone=PHONE, role='artist'):
        body = {'phone_number': phone}
        if role:
            body['role'] = role
        return self.anon.post(OTP, body)

    def verify(self, phone=PHONE, otp=None):
        otp = otp if otp is not None else self.user().otp
        return self.anon.post(VERIFY, {'phone_number': phone, 'otp': otp})

    def come_back(self, phone=PHONE):
        self.assertEqual(self.request_code(phone).status_code, 200)
        return self.verify(phone)

    # ── the same artist comes back ───────────────────────────────────────────────────────────────
    def test_a_deleted_artist_comes_back_as_the_same_artist_with_everything_kept(self):
        ArtistProfile.objects.filter(artist_id=self.artist_id).update(display_name='Ayesha', bio='Bridal artist', city='Pune')
        before = {'users': User.objects.count(), 'profiles': ArtistProfile.objects.count(), 'bookings': Booking.objects.count()}
        self.delete_account()
        sent = self.sms.call_count
        resp = self.come_back()
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.sms.call_count, sent + 1)                      # a real code was sent
        self.assertEqual(resp.data['data']['user_id'], self.user_id)
        user = self.user()
        self.assertTrue(user.is_active)
        self.assertIsNone(user.self_deactivated_at)
        profile = ArtistProfile.objects.get(user_id=self.user_id)
        self.assertEqual(profile.artist_id, self.artist_id)                  # same identity
        self.assertEqual((profile.display_name, profile.bio, profile.city), ('Ayesha', 'Bridal artist', 'Pune'))
        self.assertEqual(profile.approval_status.name, 'approved')           # approval is not re-granted or reset
        self.assertTrue(profile.registration_fee_exempt)
        self.assertFalse(profile.is_accepting_bookings)                      # the artist must switch bookings on again
        self.assertEqual({'users': User.objects.count(), 'profiles': ArtistProfile.objects.count(), 'bookings': Booking.objects.count()}, before)
        self.assertEqual(Booking.objects.filter(booking_id=self.booking_id).count(), 1)
        self.assertTrue(PricingPackage.objects.filter(package_id=self.package.package_id, artist_id=self.artist_id).exists())

    def test_the_returning_artist_can_use_the_app_and_is_not_visible_until_bookings_are_on(self):
        self.delete_account()
        token = self.come_back().data['data']['access_token']
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + token)
        self.assertEqual(client.get('/artists/profile/get/').status_code, 200)
        found = self.client.get('/customers/artists/get/', {'artist_id': self.artist_id})
        self.assertEqual(found.status_code, 400)                             # bookings are OFF
        ArtistProfile.objects.filter(artist_id=self.artist_id).update(is_accepting_bookings=True)
        self.assertEqual(self.client.get('/customers/artists/get/', {'artist_id': self.artist_id}).status_code, 200)

    def test_an_incomplete_pending_profile_comes_back_unchanged(self):
        pending = ArtistProfile.objects.get(artist_id=self.artist_id)
        from sunndari_apps.core.models.approval_status import ApprovalStatus
        pending.approval_status = ApprovalStatus.objects.get(name='pending')
        pending.registration_fee_exempt = False
        pending.save()
        self.delete_account()
        self.assertEqual(self.come_back().status_code, 200)
        again = ArtistProfile.objects.get(artist_id=self.artist_id)
        self.assertEqual(again.approval_status.name, 'pending')
        self.assertFalse(again.registration_fee_exempt)

    def test_a_long_absence_makes_no_difference(self):
        self.delete_account()
        User.objects.filter(user_id=self.user_id).update(self_deactivated_at=timezone.now() - timedelta(days=900))
        self.assertEqual(self.come_back().status_code, 200)
        self.assertTrue(self.user().is_active)

    def test_every_way_of_writing_the_number_finds_the_same_account(self):
        for written in ('9200000001', '919200000001', '+91 92000 00001'):
            if self.user().is_active:
                self.delete_account()
            User.objects.filter(user_id=self.user_id).update(otp_expiry=None)
            resp = self.come_back(written)
            self.assertEqual(resp.status_code, 200, written)
            self.assertEqual(resp.data['data']['user_id'], self.user_id)
            self.artist_client = self.reauth()
        self.assertEqual(User.objects.filter(phone_number__endswith='9200000001').count(), 1)
        self.assertEqual(ArtistProfile.objects.filter(user_id=self.user_id).count(), 1)

    def reauth(self):
        from tests.test_customers import make_client
        return make_client(self.user())

    def test_the_artist_can_delete_and_return_again(self):
        for _ in range(2):
            self.delete_account()
            self.assertEqual(self.come_back().status_code, 200)
            self.artist_client = self.reauth()
            User.objects.filter(user_id=self.user_id).update(otp_expiry=None)
        self.assertEqual(ArtistProfile.objects.filter(user_id=self.user_id).count(), 1)

    # ── nothing comes back without proof of the number ───────────────────────────────────────────
    def test_asking_for_a_code_alone_reactivates_nothing(self):
        self.delete_account()
        self.assertEqual(self.request_code().status_code, 200)
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertIsNotNone(user.self_deactivated_at)

    def test_a_wrong_code_reactivates_nothing_and_counts_as_an_attempt(self):
        self.delete_account()
        self.request_code()
        wrong = 111111 if self.user().otp != 111111 else 222222
        resp = self.verify(otp=wrong)
        self.assertEqual(resp.status_code, 400)
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertEqual(user.otp_attempts, 1)

    def test_a_code_sent_before_the_delete_cannot_bring_the_account_back(self):
        self.request_code()                                                  # a login code is waiting ...
        stale = self.user().otp
        self.delete_account()                                                # ... then the artist deletes the account
        self.assertEqual(self.verify(otp=stale).status_code, 400)
        self.assertFalse(self.user().is_active)

    def test_a_code_works_once(self):
        self.delete_account()
        self.request_code()
        code = self.user().otp
        self.assertEqual(self.verify(otp=code).status_code, 200)
        self.assertEqual(self.verify(otp=code).status_code, 400)

    def test_a_login_without_the_artist_role_sends_nothing_and_reactivates_nothing(self):
        self.delete_account()
        sent = self.sms.call_count
        self.assertEqual(self.request_code(role=None).status_code, 200)       # the same silent reply as before
        self.assertEqual(self.sms.call_count, sent)
        self.assertIsNone(self.user().otp)
        self.assertEqual(self.verify(otp=123456).status_code, 400)
        self.assertFalse(self.user().is_active)

    def test_the_customer_role_on_a_deleted_artist_number_is_a_separate_new_account(self):
        self.delete_account()
        resp = self.request_code(role='customer')
        self.assertEqual(resp.status_code, 200)
        customer = User.objects.get(phone_number=self.user().phone_number, role='customer')
        self.assertNotEqual(customer.user_id, self.user_id)
        self.assertTrue(customer.is_active)
        self.assertFalse(self.user().is_active)                              # the deleted artist is untouched
        self.assertIsNotNone(self.user().self_deactivated_at)

    # ── an account an admin switched off never returns this way ──────────────────────────────────
    def test_an_admin_deactivated_artist_stays_deactivated(self):
        User.objects.filter(user_id=self.user_id).update(is_active=False)    # no marker: not a self-delete
        sent = self.sms.call_count
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.sms.call_count, sent)
        User.objects.filter(user_id=self.user_id).update(otp=654321, otp_expiry=timezone.now() + timedelta(minutes=5))
        resp = self.verify(otp=654321)                                       # even with a valid code planted
        self.assertEqual(resp.status_code, 403)
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertIsNone(user.self_deactivated_at)

    def test_an_active_artist_registering_again_is_unchanged(self):
        self.assertEqual(self.come_back().status_code, 200)
        user = self.user()
        self.assertTrue(user.is_active)
        self.assertIsNone(user.self_deactivated_at)
        self.assertEqual(User.objects.filter(role='artist').count(), 1)

    # ── a failure partway leaves the account deleted ─────────────────────────────────────────────
    def test_a_failure_while_signing_in_rolls_the_reactivation_back(self):
        self.delete_account()
        self.request_code()
        code = self.user().otp
        client = APIClient(raise_request_exception=False)
        with patch('sunndari_apps.authentication.views.generate_jwt_token', side_effect=RuntimeError('boom')):
            resp = client.post(VERIFY, {'phone_number': PHONE, 'otp': code})
        self.assertEqual(resp.status_code, 500)
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertIsNotNone(user.self_deactivated_at)
        self.assertEqual(user.otp, code)                                     # the code is still there for the retry
        self.assertEqual(self.verify(otp=code).status_code, 200)             # and the retry works

    def test_deleting_clears_a_waiting_code(self):
        self.request_code()
        self.assertIsNotNone(self.user().otp)
        self.delete_account()
        user = self.user()
        self.assertIsNone(user.otp)
        self.assertIsNone(user.otp_expiry)
