"""How real users break the artist delete / return flow and the new phone rule, one test per way, plus the whole lifecycle in
one walk. Every test asserts the SAFE outcome: money is never kept for an artist who cannot answer, history never breaks,
old tokens never come back to life, odd ways of typing a number never open a second account, and a deleted artist is
never treated as live."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.authentication.utils import generate_refresh_token
from sunndari_apps.core.tasks import eligible_artist_user_ids
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.test_customers import make_client
from tests.test_failure_modes import GatewayFixture

OTP = '/auth/phone-otp/request/'
VERIFY = '/auth/phone-otp/verify/'
REGISTER = '/auth/register/'
DELETE = '/artists/account/delete/'
PHONE = '+919200000001'


class _Base(GatewayFixture, TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        self.sms = patcher.start()
        self.addCleanup(patcher.stop)
        self.anon = APIClient()
        self.user_id, self.artist_id = self.profile.user_id, self.profile.artist_id

    def delete_account(self, expect=200):
        resp = self.artist_client.delete(f'{DELETE}?user_id={self.user_id}')
        self.assertEqual(resp.status_code, expect, resp.content)
        return resp

    def user(self):
        return User.objects.get(user_id=self.user_id)

    def come_back(self, phone=PHONE):
        self.assertEqual(self.anon.post(OTP, {'phone_number': phone, 'role': 'artist'}).status_code, 200)
        User.objects.filter(user_id=self.user_id).update()      # (the code is read straight from the account)
        return self.anon.post(VERIFY, {'phone_number': phone, 'otp': self.user().otp, 'role': 'artist'})


class RealUserBreaksIt(_Base):

    # 1. The customer is half way through paying when the artist deletes the account.
    def test_a_payment_already_started_when_the_artist_deletes_is_refunded_not_kept(self):
        resp = self._initiate()                                              # the checkout is open (an order exists)
        order_id, paise = resp.data['data']['gateway_order_id'], resp.data['data']['amount']
        self.delete_account()                                                # an unpaid request does not block the delete
        self._gateway_says_paid(order_id, paise)
        verified = self._verify(order_id)                                    # ... and the customer finishes paying
        payment = Payment.objects.get(booking_id=self.booking_id)
        self.assertNotEqual(verified.status_code, 200, 'the payment must not be reported as applied')
        self.assertEqual(Payment.total_settled_for_booking(booking_id=self.booking_id), 0, 'no money may stay on this booking')
        self.assertEqual(payment.status.name, 'refunded')
        self.gateway.payment.refund.assert_called_once()

    def test_the_same_money_is_refunded_when_only_the_gateway_webhook_arrives(self):
        # The customer's app was closed after paying, so the signed webhook is the only thing that tells the server.
        from sunndari.config import Configurations
        from tests.test_payment_reliability import _Flow, SECRET
        from sunndari_apps.notifications.models.notification import Notification
        resp = self._initiate()
        order_id, paise = resp.data['data']['gateway_order_id'], resp.data['data']['amount']
        self.delete_account()
        with patch.object(Configurations, 'razorpay_webhook_secret', SECRET):
            flow = _Flow()
            event = flow.captured_event(order_id, paise)
            self.assertEqual(flow.post_webhook(event).status_code, 200)
            self.assertEqual(flow.post_webhook(event).status_code, 200)       # a redelivery changes nothing
        self.assertEqual(Payment.total_settled_for_booking(booking_id=self.booking_id), 0)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'refunded')
        self.gateway.payment.refund.assert_called_once()
        self.assertFalse(Notification.objects.filter(user_id=self.customer.user_id, type='payment_status',
                                                     message='Your payment was received successfully.').exists())

    # 2. The customer opens their history after the artist has gone.
    def test_the_customers_history_still_opens_after_the_artist_has_gone(self):
        self.delete_account()
        listing = self.client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 10})
        self.assertEqual(listing.status_code, 200, listing.content)
        self.assertEqual(len(listing.data['data']['data']), 1)
        one = self.client.get('/customers/bookings/get/', {'booking_id': self.booking_id})
        self.assertEqual(one.status_code, 200, one.content)
        cancelled = self.client.put('/customers/bookings/cancel/', {'booking_id': self.booking_id}, format='json')
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'cancelled')

    # 3. A stolen or forgotten device still holds a token from before the delete.
    def test_tokens_from_before_the_delete_stay_dead_after_the_artist_returns(self):
        old_client = self.artist_client
        old_refresh = generate_refresh_token(self.user())
        User.objects.filter(user_id=self.user_id).update(refresh_token=old_refresh)
        self.delete_account()
        back = self.come_back()
        self.assertEqual(back.status_code, 200, back.content)
        self.assertEqual(old_client.get('/artists/profile/get/').status_code, 401)
        refreshed = self.anon.post('/auth/token/refresh/', {'refresh_token': old_refresh}, format='json')
        self.assertNotEqual(refreshed.status_code, 200)
        fresh = APIClient()
        fresh.credentials(HTTP_AUTHORIZATION='Bearer ' + back.data['data']['access_token'])
        self.assertEqual(fresh.get('/artists/profile/get/').status_code, 200)

    # 4. People type the same number in all sorts of ways.
    def test_odd_ways_of_typing_the_number_never_open_a_second_account(self):
        written = ['9200000001', '09200000001', '919200000001', '+919200000001', '+91 92000 00001', '+91-92000-00001',
                   '(+91) 92000 00001', ' +91 9200000001 ']
        users_before = User.objects.count()
        for index, number in enumerate(written):                             # as a customer: one account, however it is typed
            resp = self.anon.post(OTP, {'phone_number': number, 'role': 'customer'})
            self.assertEqual(resp.status_code, 200 if index == 0 else 400, (number, resp.content))   # then the resend wait
            registered = self.anon.post(REGISTER, {'name': 'X', 'phone_number': number, 'password': 'Str0ng!Pass#9', 'role': 'customer'})
            self.assertEqual(registered.status_code, 400, (number, registered.content))   # password sign-up: unchanged until its own task
        self.assertEqual(User.objects.count(), users_before + 1)
        self.assertEqual(User.objects.filter(role='customer', phone_number__endswith='9200000001').count(), 1)
        self.delete_account()
        for number in written:                                               # a deleted artist: the customer account is still the one
            self.assertIn(self.anon.post(OTP, {'phone_number': number, 'role': 'customer'}).status_code, (200, 400), number)
        self.assertEqual(User.objects.count(), users_before + 1)
        for number in ('09200000001', '+91 92000 00001'):                    # and the artist returns through any of them
            if self.user().is_active:
                self.delete_account()
            User.objects.filter(user_id=self.user_id).update(otp_expiry=None)
            back = self.come_back(number)
            self.assertEqual(back.status_code, 200, (number, back.content))
            self.assertEqual(back.data['data']['user_id'], self.user_id)
            self.artist_client = make_client(self.user())
        self.assertEqual(User.objects.count(), users_before + 1)       # the artist's own account came back; nothing else was opened
        self.assertEqual(ArtistProfile.objects.filter(user_id=self.user_id).count(), 1)

    # 5. The platform keeps talking to someone who has left.
    def test_a_deleted_artist_gets_no_service_announcements_until_they_return(self):
        self.assertIn(self.user_id, list(eligible_artist_user_ids()))
        self.delete_account()
        self.assertNotIn(self.user_id, list(eligible_artist_user_ids()))
        self.come_back()
        self.assertIn(self.user_id, list(eligible_artist_user_ids()))        # approval was kept, so they are eligible again


class WholeLifecycleTest(_Base):
    """One walk through every new rule, in the order a real artist and customer would meet them."""

    def test_pay_refuse_cancel_delete_vanish_return_and_reappear(self):
        # a customer pays: the artist cannot leave now
        self._pay()
        refused = self.artist_client.delete(f'{DELETE}?user_id={self.user_id}')
        self.assertEqual(refused.status_code, 400)
        self.assertIn(Constants.artist_has_open_bookings, refused.data['message'])
        self.assertTrue(self.user().is_active)
        # the artist cancels that booking (the customer is refunded), then can leave
        cancelled = self.artist_client.put('/artists/bookings/update_status/', {
            'booking_id': self.booking_id, 'status': 'cancelled', 'cancellation_reason': 'Not available'}, format='json')
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        self.delete_account()
        # customers no longer find the artist, but their history is whole
        self.assertEqual(self.client.get('/customers/artists/get/', {'artist_id': self.artist_id}).status_code, 400)
        history = self.client.get('/customers/bookings/get/', {'booking_id': self.booking_id})
        self.assertEqual(history.status_code, 200)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'cancelled')
        # the old session is dead, login without proof is refused
        self.assertEqual(self.artist_client.get('/artists/profile/get/').status_code, 401)
        self.assertEqual(self.anon.post(VERIFY, {'phone_number': PHONE, 'otp': 123456}).status_code, 400)
        # the artist returns through the normal OTP flow: same account, bookings still OFF, so still not listed
        back = self.come_back()
        self.assertEqual(back.status_code, 200, back.content)
        self.assertEqual(back.data['data']['user_id'], self.user_id)
        profile = ArtistProfile.objects.get(user_id=self.user_id)
        self.assertEqual((profile.artist_id, profile.approval_status.name, profile.is_accepting_bookings), (self.artist_id, 'approved', False))
        self.assertEqual(self.client.get('/customers/artists/get/', {'artist_id': self.artist_id}).status_code, 400)
        # the artist switches bookings on again and is live as before
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + back.data['data']['access_token'])
        ArtistProfile.objects.filter(artist_id=self.artist_id).update(is_accepting_bookings=True)
        self.assertEqual(client.get('/artists/profile/get/').status_code, 200)
        self.assertEqual(self.client.get('/customers/artists/get/', {'artist_id': self.artist_id}).status_code, 200)
        self.assertEqual(User.objects.filter(role='artist').count(), 1)
