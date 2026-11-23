"""Feature 2 of the three-requirement round: a payment that fails must not send the Artist or the Customer any notification
(push, in-app list or email). The customer already sees the failure on screen from the API response, and the artist never
needs to hear about a payment that did not happen. Success notices, and the refund notices for money that really moves, stay.

Each test makes one failure happen and asserts that nobody's notification list grew; the last tests assert the success
notifications are still there, so silence cannot come from notifications being broken."""
from datetime import timedelta
from unittest.mock import patch

import razorpay
from django.test import TestCase
from django.utils import timezone

from sunndari_apps.customers.models import Booking
from sunndari_apps.customers.tasks import cancel_stale_pending_bookings
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from tests.test_failure_modes import GatewayFixture
from tests.test_payment_reliability import _Flow, SECRET
from sunndari.config import Configurations

VERIFY = '/customers/payments/verify/'


class PaymentFailureSilenceTest(GatewayFixture, TestCase):

    def setUp(self):
        super().setUp()
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.baseline = self.counts()

    def counts(self):
        """Notifications held by the artist and by the customer."""
        return {
            'artist': Notification.objects.filter(user_id=self.profile.user_id).count(),
            'customer': Notification.objects.filter(user_id=self.customer.user_id).count(),
        }

    def assert_silent(self, what):
        self.assertEqual(self.counts(), self.baseline, f'{what} must not notify the artist or the customer')

    def open_order(self):
        resp = self._initiate()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.baseline = self.counts()
        return resp.data['data']['gateway_order_id'], resp.data['data']['amount']

    # ── the ways a payment can fail ──────────────────────────────────────────────────────────────
    def test_a_bad_signature_on_verify_sends_nothing(self):
        order_id, _ = self.open_order()
        self.gateway.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad')
        resp = self._verify(order_id)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'failed')
        self.assert_silent('a failed signature')

    def test_a_payment_the_gateway_did_not_capture_sends_nothing(self):
        order_id, paise = self.open_order()
        self._gateway_says_paid(order_id, paise)
        self.gateway.payment.fetch.return_value = {'id': 'pay_x', 'order_id': order_id, 'status': 'failed', 'amount': paise}
        resp = self._verify(order_id)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'failed')
        self.assert_silent('a payment the gateway reports as failed')

    def test_the_gateway_refusing_to_open_the_order_sends_nothing(self):
        self.gateway.order.create.side_effect = razorpay.errors.GatewayError('down')
        resp = self._initiate()
        self.assertNotEqual(resp.status_code, 201)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'failed')
        self.assert_silent('a gateway failure at checkout')

    def test_a_payment_failed_webhook_sends_nothing_even_when_it_arrives_twice(self):
        order_id, paise = self.open_order()
        event = {'event': 'payment.failed', 'payload': {'payment': {'entity': {
            'id': 'pay_wh', 'order_id': order_id, 'amount': paise, 'status': 'failed',
            'error_description': 'Payment failed'}}}}
        flow = _Flow()
        for _ in range(2):
            self.assertEqual(flow.post_webhook(event).status_code, 200)
        self.assert_silent('a payment.failed webhook')

    def test_an_unpaid_checkout_that_expires_sends_no_payment_failure_notice(self):
        self.open_order()
        Booking.objects.filter(booking_id=self.booking_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        cancel_stale_pending_bookings()
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'cancelled')
        new = Notification.objects.filter(user_id__in=[self.profile.user_id, self.customer.user_id], type='payment_status')
        self.assertFalse(new.exists(), 'expiry must not produce a payment-status notice')
        self.assertEqual(Notification.objects.filter(user_id=self.profile.user_id).count(), self.baseline['artist'])

    # ── the notifications that must still exist ───────────────────────────────────────────────────
    def test_a_successful_payment_still_notifies_the_customer_and_the_artist(self):
        order_id, paise = self.open_order()
        self._gateway_says_paid(order_id, paise)
        self.assertEqual(self._verify(order_id).status_code, 200)
        after = self.counts()
        self.assertGreater(after['customer'], self.baseline['customer'])
        self.assertGreater(after['artist'], self.baseline['artist'])
        self.assertTrue(Notification.objects.filter(
            user_id=self.customer.user_id, type='payment_status', message='Your payment was received successfully.').exists())

    def test_a_failure_followed_by_a_good_retry_notifies_only_about_the_success(self):
        order_id, _ = self.open_order()
        self.gateway.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad')
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assert_silent('the failed attempt')
        self.gateway.utility.verify_payment_signature.side_effect = None
        retry_id, paise = self.open_order()
        self._gateway_says_paid(retry_id, paise)
        self.assertEqual(self._verify(retry_id).status_code, 200)
        titles = list(Notification.objects.filter(user_id=self.customer.user_id, type='payment_status').values_list('message', flat=True))
        self.assertEqual(titles, ['Your payment was received successfully.'])
