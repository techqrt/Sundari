"""A customer deleting their own account (DELETE /customers/account/delete/?user_id=): the account is switched off, never
erased, and the same customer can come back with the same phone number through the normal OTP flow. Only the owner can do
it, never with a paid booking still open, never touching the artist or anyone else, and money that lands after the
customer has left goes straight back."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.customers.models import Booking
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CustomerWallet
from tests.test_failure_modes import GatewayFixture
from tests.test_payment_reliability import _Flow, SECRET

OTP = '/auth/phone-otp/request/'
VERIFY = '/auth/phone-otp/verify/'
DELETE = '/customers/account/delete/'
PHONE = '+919200000002'                                   # the customer of GatewayFixture


class _Base(GatewayFixture, TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)
        self.anon = APIClient()
        self.uid = self.customer.user_id

    def delete_account(self, expect=200, user_id=None, client=None):
        resp = (client or self.client).delete(f'{DELETE}?user_id={self.uid if user_id is None else user_id}')
        self.assertEqual(resp.status_code, expect, resp.content)
        return resp

    def user(self):
        return User.objects.get(user_id=self.uid)

    def set_status(self, name):
        Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name=name))

    def request_code(self, role='customer', phone=PHONE):
        body = {'phone_number': phone}
        if role:
            body['role'] = role
        return self.anon.post(OTP, body)

    def verify(self, otp=None, phone=PHONE):
        return self.anon.post(VERIFY, {'phone_number': phone, 'otp': otp if otp is not None else self.user().otp})

    def come_back(self):
        self.assertEqual(self.request_code().status_code, 200)
        return self.verify()


class CustomerAccountDeleteTest(_Base):

    def test_deleting_switches_the_account_off_and_keeps_every_row(self):
        CustomerWallet.objects.update_or_create(customer_id=self.uid, defaults={'balance_coins': 120})
        before = {'bookings': Booking.objects.count(), 'users': User.objects.count()}
        resp = self.delete_account()
        self.assertEqual(resp.data['message'], 'Account deleted successfully')
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertIsNotNone(user.self_deactivated_at)
        self.assertEqual((user.access_token, user.refresh_token, user.fcm_token, user.otp), ('', '', None, None))
        self.assertEqual({'bookings': Booking.objects.count(), 'users': User.objects.count()}, before)
        self.assertEqual(CustomerWallet.objects.get(customer_id=self.uid).balance_coins, 120)    # the coins are kept
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).customer_id, self.uid)

    def test_the_old_token_stops_working_at_once(self):
        self.assertEqual(self.client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5}).status_code, 200)
        self.delete_account()
        self.assertEqual(self.client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5}).status_code, 401)
        self.assertEqual(self.client.delete(f'{DELETE}?user_id={self.uid}').status_code, 401)

    def test_the_artist_and_everyone_else_are_untouched_and_still_see_the_booking(self):
        self._pay()                                                       # a paid booking is what the artist can see ...
        self.set_status('completed')                                      # ... and a finished one does not stop the delete
        seen_before = self.artist_client.get('/artists/bookings/get/', {'booking_id': self.booking_id})
        self.assertEqual(seen_before.status_code, 200, seen_before.content)
        self.delete_account()
        artist = User.objects.get(user_id=self.profile.user_id)
        self.assertTrue(artist.is_active)
        self.assertIsNone(artist.self_deactivated_at)
        self.assertTrue(ArtistProfile.objects.get(artist_id=self.profile.artist_id).is_accepting_bookings)
        seen = self.artist_client.get('/artists/bookings/get/', {'booking_id': self.booking_id})
        self.assertEqual(seen.status_code, 200, seen.content)                  # the customer's name and booking still read fine
        self.assertEqual(seen.data['data']['bookingId'], self.booking_id)

    # ── who may do it ────────────────────────────────────────────────────────────────────────────
    def test_nobody_can_delete_another_account(self):
        resp = self.delete_account(expect=400, user_id=self.profile.user_id)
        self.assertIn(Constants.account_delete_not_yours, resp.data['message'])
        self.assertTrue(self.user().is_active)
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)

    def test_an_artist_cannot_use_it_and_stays_untouched(self):
        resp = self.delete_account(expect=400, user_id=self.profile.user_id, client=self.artist_client)
        self.assertIn(Constants.user_not_found, resp.data['message'])
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)

    def test_the_id_is_required_and_a_login_is_too(self):
        self.assertEqual(self.client.delete(DELETE).status_code, 400)
        self.assertIn(APIClient().delete(f'{DELETE}?user_id={self.uid}').status_code, (401, 403))
        self.assertTrue(self.user().is_active)

    # ── open bookings ────────────────────────────────────────────────────────────────────────────
    def test_a_paid_open_booking_blocks_the_delete(self):
        self._pay()
        resp = self.delete_account(expect=400)
        self.assertIn(Constants.customer_has_open_bookings, resp.data['message'])
        user = self.user()
        self.assertTrue(user.is_active)
        self.assertIsNone(user.self_deactivated_at)

    def test_confirmed_and_in_progress_bookings_block_the_delete(self):
        for name in ('confirmed', 'in_progress'):
            self.set_status(name)
            self.delete_account(expect=400)
        self.assertTrue(self.user().is_active)

    def test_finished_cancelled_and_unpaid_bookings_do_not_block(self):
        from tests.test_customers import make_client
        for name in ('completed', 'cancelled', 'no_show', 'pending'):
            self.set_status(name)
            User.objects.filter(user_id=self.uid).update(is_active=True)
            self.client = make_client(self.user())
            self.delete_account()
            self.assertEqual(Booking.objects.filter(booking_id=self.booking_id).count(), 1)

    # ── a payment on its way when the customer leaves ────────────────────────────────────────────
    def test_a_payment_that_lands_after_the_customer_left_is_refunded_not_kept(self):
        resp = self._initiate()
        order_id, paise = resp.data['data']['gateway_order_id'], resp.data['data']['amount']
        self.delete_account()                                              # an unpaid request does not block
        artist_notes = Notification.objects.filter(user_id=self.profile.user_id).count()
        with patch.object(Configurations, 'razorpay_webhook_secret', SECRET):
            flow = _Flow()
            event = flow.captured_event(order_id, paise)
            self.assertEqual(flow.post_webhook(event).status_code, 200)
            self.assertEqual(flow.post_webhook(event).status_code, 200)    # a redelivery changes nothing
        self.assertEqual(Payment.total_settled_for_booking(booking_id=self.booking_id), 0)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'refunded')
        self.gateway.payment.refund.assert_called_once()
        self.assertEqual(Notification.objects.filter(user_id=self.profile.user_id).count(), artist_notes,
                         'the artist must not be told about a booking that was never paid')


class CustomerComesBackTest(_Base):

    def test_a_deleted_customer_comes_back_as_the_same_customer(self):
        CustomerWallet.objects.update_or_create(customer_id=self.uid, defaults={'balance_coins': 75})
        before = {'users': User.objects.count(), 'bookings': Booking.objects.count()}
        self.delete_account()
        sent = self.sms.call_count
        back = self.come_back()
        self.assertEqual(back.status_code, 200, back.content)
        self.assertEqual(self.sms.call_count, sent + 1)
        self.assertEqual(back.data['data']['user_id'], self.uid)
        user = self.user()
        self.assertTrue(user.is_active)
        self.assertIsNone(user.self_deactivated_at)
        self.assertEqual({'users': User.objects.count(), 'bookings': Booking.objects.count()}, before)
        self.assertEqual(CustomerWallet.objects.get(customer_id=self.uid).balance_coins, 75)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).customer_id, self.uid)

    def test_the_returning_customer_uses_the_app_and_the_old_token_stays_dead(self):
        self.delete_account()
        back = self.come_back()
        self.assertEqual(self.client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5}).status_code, 401)
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION='Bearer ' + back.data['data']['access_token'])
        listing = fresh.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5})
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.data['data']['data']), 1)             # the history is all there

    def test_nothing_comes_back_without_the_right_code(self):
        self.delete_account()
        self.assertEqual(self.request_code().status_code, 200)
        self.assertFalse(self.user().is_active)                            # asking alone does nothing
        wrong = 111111 if self.user().otp != 111111 else 222222
        self.assertEqual(self.verify(otp=wrong).status_code, 400)
        self.assertFalse(self.user().is_active)

    def test_a_code_sent_before_the_delete_cannot_bring_the_account_back(self):
        self.request_code()
        stale = self.user().otp
        self.delete_account()
        self.assertEqual(self.verify(otp=stale).status_code, 400)
        self.assertFalse(self.user().is_active)

    def test_a_login_without_a_role_sends_nothing(self):
        self.delete_account()
        sent = self.sms.call_count
        self.assertEqual(self.request_code(role=None).status_code, 200)
        self.assertEqual(self.sms.call_count, sent)
        self.assertFalse(self.user().is_active)

    def test_the_artist_role_on_a_deleted_customer_number_is_a_separate_new_account(self):
        self.delete_account()
        resp = self.request_code(role='artist')
        self.assertEqual(resp.status_code, 200)
        artist = User.objects.get(phone_number=self.user().phone_number, role='artist')
        self.assertNotEqual(artist.user_id, self.uid)
        self.assertTrue(artist.is_active)
        self.assertFalse(self.user().is_active)                              # the deleted customer is untouched
        self.assertIsNotNone(self.user().self_deactivated_at)

    def test_a_customer_an_admin_switched_off_stays_off(self):
        User.objects.filter(user_id=self.uid).update(is_active=False)
        sent = self.sms.call_count
        self.assertEqual(self.request_code().status_code, 200)
        self.assertEqual(self.sms.call_count, sent)
        User.objects.filter(user_id=self.uid).update(otp=654321, otp_expiry=timezone.now() + timedelta(minutes=5))
        self.assertEqual(self.verify(otp=654321).status_code, 403)
        self.assertFalse(self.user().is_active)

    def test_password_sign_up_cannot_reuse_a_deleted_customers_number(self):
        self.delete_account()
        resp = self.anon.post('/auth/register/', {'name': 'X', 'phone_number': PHONE, 'password': 'Str0ng!Pass#9', 'role': 'customer'})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 1)

    def test_a_failure_while_signing_in_rolls_the_return_back(self):
        self.delete_account()
        self.request_code()
        code = self.user().otp
        with patch('sunndari_apps.authentication.views.generate_jwt_token', side_effect=RuntimeError('boom')):
            resp = APIClient(raise_request_exception=False).post(VERIFY, {'phone_number': PHONE, 'otp': code})
        self.assertEqual(resp.status_code, 500)
        user = self.user()
        self.assertFalse(user.is_active)
        self.assertIsNotNone(user.self_deactivated_at)
        self.assertEqual(self.verify(otp=code).status_code, 200)

    def test_the_customer_can_delete_and_return_more_than_once(self):
        from tests.test_customers import make_client
        for _ in range(2):
            self.delete_account()
            User.objects.filter(user_id=self.uid).update(otp_expiry=None)
            self.assertEqual(self.come_back().status_code, 200)
            self.client = make_client(self.user())
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 1)
