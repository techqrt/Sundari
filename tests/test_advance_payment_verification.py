"""Feature 3 of the advance-payment work: the 20% advance goes through the existing verify, webhook and reconciliation paths
safely (it only counts once the gateway has really captured it, repeats and races are harmless, a failure never marks it paid,
the remaining balance stays accurate), and an artist-declared cash balance is never sent to the payment gateway."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import razorpay
from django.utils import timezone

from sunndari.config import Configurations
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models import Booking
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.payments.tasks import reconcile_pending_payments, retry_owed_refunds

from tests.booking_address import address_for
from tests.test_customers import make_customer
from tests.test_payment_reliability import SECRET, WEBHOOK, _Flow


class AdvanceFlow(_Flow):
    """A ₹2000 booking on the advance plan (advance ₹400 = 40000 paise) with the mocked gateway of the other payment tests."""
    ADVANCE_PAISE = 40000

    def setUp(self):
        super().setUp()
        first = Booking.objects.get(booking_id=self.booking_id)
        resp = self.client.post('/customers/bookings/create/', {
            **address_for(self.client), 'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
            'location_type_id': first.location_type_id, 'booking_date': first.booking_date.strftime('%d-%m-%y'),
            'start_time': '14:00:00', 'payment_option': 'advance'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.booking_id = resp.data['data']['booking_id']
        self.assertEqual(resp.data['data']['advanceAmount'], '400.00')

    def summary(self, client=None):
        resp = (client or self.client).get('/customers/bookings/get/', {'booking_id': self.booking_id})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.data['data']

    def pay_advance(self):
        resp = self._initiate()
        order_id = resp.data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, resp.data['data']['amount'])
        self.assertEqual(self._verify(order_id).status_code, 200)
        return order_id

    def accept(self):
        return self.artist_client.put(
            '/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'confirmed'}, format='json')

    def alerts(self, kind):
        return Notification.objects.filter(booking_id=self.booking_id, type=kind).count()


class AdvanceVerifyTest(AdvanceFlow):
    def test_a_verified_advance_is_recorded_in_full(self):
        order_id = self.pay_advance()
        payment = Payment.objects.get(booking_id=self.booking_id)
        self.assertEqual((payment.status.name, payment.payment_type, payment.amount), ('paid', 'advance', Decimal('400.00')))
        self.assertEqual((payment.gateway, payment.gateway_order_id, payment.gateway_payment_id), ('razorpay', order_id, 'pay_ok'))
        self.assertIsNotNone(payment.paid_at)
        self.assertIsNone(payment.failure_reason)
        # Commission and the artist's share are worked out on the amount actually paid online, and add back up to it.
        expected_commission = round(Decimal('400.00') * self.profile.commission_rate / 100, 2)
        self.assertEqual(payment.commission_amount, expected_commission)
        self.assertEqual(payment.commission_amount + payment.artist_payout_amount, Decimal('400.00'))
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).total_amount, Decimal('2000.00'))
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'pending')

    def test_the_remaining_balance_follows_every_step(self):
        first = self.summary()
        self.assertEqual((first['paymentStatus'], first['paymentSummary']['paidAmount'], first['paymentSummary']['balanceDue']),
                         ('unpaid', '0.00', '2000.00'))
        self.pay_advance()
        second = self.summary()
        self.assertEqual((second['paymentStatus'], second['paymentSummary']['paidAmount'], second['paymentSummary']['balanceDue']),
                         ('partially_paid', '400.00', '1600.00'))
        resp = self._initiate(payment_type='balance')                                # the rest, online (asked for by name)
        self.assertEqual(resp.data['data']['amount'], 160000)
        self._gateway_says_paid(resp.data['data']['gateway_order_id'], 160000, payment_id='pay_rest')
        self.assertEqual(self._verify(resp.data['data']['gateway_order_id'], payment_id='pay_rest').status_code, 200)
        third = self.summary()
        self.assertEqual((third['paymentStatus'], third['paymentSummary']['paidAmount'], third['paymentSummary']['balanceDue']),
                         ('paid', '2000.00', '0.00'))
        kinds = list(Payment.objects.filter(booking_id=self.booking_id).order_by('payment_id').values_list('payment_type', flat=True))
        self.assertEqual(kinds, ['advance', 'balance'])

    def test_a_short_order_never_counts(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, self.ADVANCE_PAISE, amount=self.ADVANCE_PAISE - 100)   # the order says less was paid
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'failed')
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)
        self.assertEqual(self.accept().status_code, 400)

    def test_a_payment_the_gateway_has_not_captured_never_counts(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        self.gateway.payment.fetch.return_value = {'id': 'pay_ok', 'order_id': order_id, 'status': 'authorized', 'amount': self.ADVANCE_PAISE}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': self.ADVANCE_PAISE, 'amount_paid': 0, 'status': 'attempted'}
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)
        self.assertEqual(self.summary()['paymentStatus'], 'unpaid')

    def test_each_gateway_check_alone_is_enough_to_refuse_the_advance(self):
        # One thing wrong at a time, everything else looking perfect: every check must stand on its own.
        deviations = {
            'payment not captured': lambda order_id: self.gateway.payment.fetch.return_value.update(status='authorized'),
            'payment belongs to another order': lambda order_id: self.gateway.payment.fetch.return_value.update(order_id='order_other'),
            'order not fully paid': lambda order_id: self.gateway.order.fetch.return_value.update(amount_paid=0),
            'order not marked paid': lambda order_id: self.gateway.order.fetch.return_value.update(status='attempted'),
            'order for another amount': lambda order_id: self.gateway.order.fetch.return_value.update(amount=self.ADVANCE_PAISE + 100, amount_paid=self.ADVANCE_PAISE + 100),
        }
        for label, deviate in deviations.items():
            order_id = self._initiate().data['data']['gateway_order_id']
            self._gateway_says_paid(order_id, self.ADVANCE_PAISE)
            deviate(order_id)
            self.assertEqual(self._verify(order_id).status_code, 400, label)
            self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0, label)
        self.assertEqual(self.accept().status_code, 400)

    def test_a_forged_signature_never_counts(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, self.ADVANCE_PAISE)
        self.gateway.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad')
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)
        self.assertEqual(self.accept().status_code, 400)

    def test_a_payment_for_a_different_order_amount_than_the_advance_is_refused(self):
        # A capture of the full total against the advance order is not the advance: the quoted amount is what is checked.
        order_id = self._initiate().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, 200000)
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_verifying_twice_is_a_safe_no_op(self):
        order_id = self.pay_advance()
        again = self._verify(order_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(Payment.objects.filter(booking_id=self.booking_id, status__name='paid').count(), 1)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('400.00'))
        self.assertEqual(self.alerts('new_booking_alert'), 1)

    def test_someone_elses_verify_is_refused(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, self.ADVANCE_PAISE)
        other, _ = make_customer(phone_number='+919200000077')
        self.assertEqual(self._verify(order_id, client=other).status_code, 400)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_the_artist_hears_of_the_booking_only_once_the_advance_is_paid_and_only_once(self):
        self._initiate()
        self.assertEqual(self.alerts('new_booking_alert'), 0)
        order_id = Payment.objects.get(booking_id=self.booking_id).gateway_order_id
        self._gateway_says_paid(order_id, self.ADVANCE_PAISE)
        self._verify(order_id)
        self._verify(order_id)
        self.assertEqual(self.alerts('new_booking_alert'), 1)

    def test_a_failed_advance_can_be_retried_and_only_the_paid_one_counts(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, self.ADVANCE_PAISE, amount=1)
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.pay_advance()
        rows = list(Payment.objects.filter(booking_id=self.booking_id).order_by('payment_id').values_list('status__name', 'amount'))
        self.assertEqual(rows, [('failed', Decimal('400.00')), ('paid', Decimal('400.00'))])
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('400.00'))
        self.assertEqual(self.accept().status_code, 200)

    def test_an_advance_booking_is_accepted_once_verified(self):
        self.pay_advance()
        self.assertEqual(self.accept().status_code, 200)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'confirmed')


class AdvanceWebhookAndReconcileTest(AdvanceFlow):
    def setUp(self):
        super().setUp()
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_advance(self):
        resp = self._initiate()
        return resp.data['data']['gateway_order_id'], resp.data['data']['amount']

    def test_a_signed_capture_settles_the_advance_even_if_the_app_never_called_verify(self):
        order_id, paise = self.open_advance()
        self.assertEqual(paise, self.ADVANCE_PAISE)
        self.assertEqual(self.post_webhook(self.captured_event(order_id, paise)).status_code, 200)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('400.00'))
        self.assertEqual(self.summary()['paymentStatus'], 'partially_paid')
        self.assertEqual(self.alerts('new_booking_alert'), 1)
        self.assertEqual(self.accept().status_code, 200)

    def test_repeated_and_reordered_deliveries_are_harmless_for_an_advance(self):
        order_id, paise = self.open_advance()
        for _ in range(3):
            self.assertEqual(self.post_webhook(self.captured_event(order_id, paise)).status_code, 200)
        self._gateway_says_paid(order_id, paise, payment_id='pay_wh')
        self.assertEqual(self._verify(order_id, payment_id='pay_wh').status_code, 200)
        self.assertEqual(Payment.objects.filter(booking_id=self.booking_id, status__name='paid').count(), 1)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('400.00'))
        self.assertEqual(Notification.objects.filter(
            user_id=self.customer.user_id, type='payment_status', booking_id=self.booking_id).count(), 1)
        self.assertEqual(self.alerts('new_booking_alert'), 1)                        # the artist is told once, not per delivery
        # A late duplicate that names another gateway payment must not rewrite the settled record.
        before = Payment.objects.get(booking_id=self.booking_id)
        self.assertEqual(self.post_webhook(self.captured_event(order_id, paise, payment_id='pay_other')).status_code, 200)
        after = Payment.objects.get(booking_id=self.booking_id)
        self.assertEqual((after.gateway_payment_id, after.paid_at), (before.gateway_payment_id, before.paid_at))

    def test_a_capture_that_is_not_the_advance_amount_is_ignored(self):
        order_id, paise = self.open_advance()
        for wrong in (paise - 100, paise + 100, 200000):
            self.post_webhook(self.captured_event(order_id, wrong))
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)
        self.assertEqual(self.summary()['paymentStatus'], 'unpaid')

    def test_a_payment_the_app_never_confirmed_is_settled_from_the_gateway(self):
        order_id, paise = self.open_advance()
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'status': 'paid'}
        self.gateway.order.payments.return_value = {'items': [{'id': 'pay_rec', 'order_id': order_id, 'status': 'captured'}]}
        Payment.objects.filter(booking_id=self.booking_id).update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(reconcile_pending_payments(), 1)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('400.00'))
        self.assertEqual(self.summary()['paymentSummary']['balanceDue'], '1600.00')
        self.assertEqual(reconcile_pending_payments(), 0)                           # nothing left to do
        self.assertEqual(self.alerts('new_booking_alert'), 1)

    def test_an_advance_never_paid_stays_pending_and_does_not_unlock_the_booking(self):
        order_id, paise = self.open_advance()
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': 0, 'status': 'created'}
        Payment.objects.filter(booking_id=self.booking_id).update(created_at=timezone.now() - timedelta(minutes=30))
        self.assertEqual(reconcile_pending_payments(), 0)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'pending')
        self.assertEqual(self.accept().status_code, 400)


class AdvanceRefundTest(AdvanceFlow):
    def setUp(self):
        super().setUp()
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)

    def declared_balance(self):
        """What the artist's Yes will record (built later): cash handed over, no gateway payment behind it."""
        paid = PaymentStatus.objects.get(name='paid')
        payment_id = Payment().create(
            booking_id=self.booking_id, customer_id=self.customer.user_id, artist_id=self.profile.artist_id,
            amount=Decimal('1600.00'), commission_amount=Decimal('160.00'), artist_payout_amount=Decimal('1440.00'),
            status_id=paid.status_id, payment_type='balance',
        )
        Payment.objects.filter(payment_id=payment_id).update(
            gateway=Payment.ARTIST_DECLARED_GATEWAY, gateway_order_id=None, paid_at=timezone.now())
        return Payment.objects.get(payment_id=payment_id)

    def test_cancelling_after_the_advance_refunds_exactly_the_advance(self):
        self.pay_advance()
        resp = self.client.put('/customers/bookings/cancel/', {'booking_id': self.booking_id}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], self.ADVANCE_PAISE)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'refunded')
        summary = self.summary()
        self.assertEqual((summary['paymentStatus'], summary['paymentSummary']['paidAmount']), ('refunded', '0.00'))

    def test_the_artist_cancelling_an_accepted_advance_booking_refunds_it_too(self):
        self.pay_advance()
        self.assertEqual(self.accept().status_code, 200)
        resp = self.artist_client.put(
            '/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'cancelled', 'reason': 'ill'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], self.ADVANCE_PAISE)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'refunded')

    def test_an_advance_captured_for_a_booking_that_was_cancelled_meanwhile_is_refunded_not_kept(self):
        order_id = self._initiate().data['data']['gateway_order_id']
        Booking.objects.filter(booking_id=self.booking_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        from sunndari_apps.customers.tasks import cancel_stale_pending_bookings
        cancel_stale_pending_bookings()
        self.assertEqual(self.post_webhook(self.captured_event(order_id, self.ADVANCE_PAISE)).status_code, 200)
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).status.name, 'refunded')
        self.post_webhook(self.captured_event(order_id, self.ADVANCE_PAISE))        # redelivery
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], self.ADVANCE_PAISE)

    def test_a_declared_cash_balance_is_never_sent_to_the_gateway_when_the_booking_is_cancelled(self):
        self.pay_advance()
        declared = self.declared_balance()
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('2000.00'))
        resp = self.client.put('/customers/bookings/cancel/', {'booking_id': self.booking_id}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.gateway.payment.refund.call_count, 1)                  # the advance only
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], self.ADVANCE_PAISE)
        declared.refresh_from_db()
        self.assertEqual(declared.status.name, 'paid')                               # cash is not a refund to the gateway
        self.assertIsNone(declared.gateway_refund_id)
        self.assertEqual(declared.refund_attempts, 0)
        self.assertFalse(Notification.objects.filter(
            booking_id=self.booking_id, type='refund_initiated', message__contains='1600').exists())

    def test_the_retry_job_never_picks_up_a_declared_cash_balance(self):
        self.pay_advance()
        declared = self.declared_balance()
        Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name='no_show'))
        first = retry_owed_refunds()
        self.assertEqual(first, {'refunded': 1, 'pending': 0, 'waiting': 0, 'escalated': 0})   # the advance only, nothing owed for cash
        self.assertEqual(retry_owed_refunds(), {'refunded': 0, 'pending': 0, 'waiting': 0, 'escalated': 0})
        self.assertEqual(self.gateway.payment.refund.call_count, 1)                  # the advance, once
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], self.ADVANCE_PAISE)
        declared.refresh_from_db()
        self.assertEqual((declared.status.name, declared.refund_attempts), ('paid', 0))

    def test_a_declared_cash_balance_is_not_counted_as_a_refund_owed_when_a_booking_is_cancelled(self):
        self.pay_advance()
        self.declared_balance()
        refunded = PaymentStatus.objects.get(name='refunded')
        self.assertEqual(Payment.mark_refunded(booking_id=self.booking_id, status_id=refunded.status_id), {'refunded': 1, 'pending': 0})

    def test_refunding_a_declared_payment_directly_does_nothing(self):
        declared = self.declared_balance()
        refunded = PaymentStatus.objects.get(name='refunded')
        self.assertFalse(Payment.refund_payment(declared, refunded.status_id))
        self.assertEqual(self.gateway.payment.refund.call_count, 0)
        declared.refresh_from_db()
        self.assertEqual(declared.status.name, 'paid')
        self.assertFalse(Notification.objects.filter(booking_id=self.booking_id, type='refund_initiated').exists())
