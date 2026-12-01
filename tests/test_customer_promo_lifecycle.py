"""Task 5 of the Customer promo codes: the life cycle of a use. It is reserved when the payment starts (Task 4), becomes
final ('redeemed') when the payment settles through verify, the webhook or reconciliation (once, however often those repeat), is
freed ('released') when the payment fails, is abandoned, is replaced, cannot be applied, or is refunded, and is taken back when a
payment that had been released is captured after all, because the discounted amount was in fact paid."""
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.customers.tasks import cancel_stale_pending_bookings, mark_missed_bookings
from sunndari_apps.payments.models import Payment
from sunndari_apps.payments.services import PaymentSettlementService
from sunndari_apps.payments.tasks import release_stale_promo_reservations
from tests.test_customer_promo_quote import PromoFixture

D = Decimal
WEBHOOK = '/customers/payments/webhook/razorpay/'
SECRET = 'whsec_promo_life'


class LifeCycleBase(PromoFixture):

    def setUp(self):
        super().setUp()
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)

    def pay(self, code='SAVE10', **extra):
        resp = self._initiate(promo_code=code, **extra)
        self.assertIn(resp.status_code, (200, 201), resp.content)
        return resp.data['data']

    def verify(self, order_id, paise, payment_id='pay_ok'):
        self._gateway_says_paid(order_id, paise, payment_id=payment_id)
        return self._verify(order_id, payment_id=payment_id)

    def webhook(self, order_id, paise, payment_id='pay_wh'):
        raw = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': {
            'id': payment_id, 'order_id': order_id, 'amount': paise, 'status': 'captured'}}}}).encode()
        signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        return APIClient().generic('POST', WEBHOOK, raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=signature)

    def use_of(self, payment_id):
        return PromoRedemption.objects.get(payment_id=payment_id).status

    def uses(self):
        return list(PromoRedemption.objects.order_by('redemption_id').values_list('status', flat=True))

    def cancel(self):
        return self.client.put('/customers/bookings/cancel/', {'booking_id': self.booking_id}, format='json')

    def age(self, payment_id, minutes=Configurations.payment_pending_window_minutes + 5):
        Payment.objects.filter(payment_id=payment_id).update(created_at=timezone.now() - timedelta(minutes=minutes))


class RedeemOnPaymentTest(LifeCycleBase, TestCase):

    def test_a_verified_payment_makes_the_use_final(self):
        data = self.pay()
        self.assertEqual(self.use_of(data['payment_id']), 'reserved')
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.use_of(data['payment_id']), 'redeemed')

    def test_repeating_the_verify_does_not_count_a_second_use(self):
        data = self.pay()
        for _ in range(3):
            self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.uses(), ['redeemed'])

    def test_the_webhook_makes_the_use_final_and_a_verify_after_it_changes_nothing(self):
        data = self.pay()
        self.assertEqual(self.webhook(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.uses(), ['redeemed'])
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.webhook(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.uses(), ['redeemed'])
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))

    def test_reconciliation_settles_through_the_same_rule(self):
        data = self.pay()
        PaymentSettlementService.apply_solo(data['payment_id'], 'pay_recon')
        PaymentSettlementService.apply_solo(data['payment_id'], 'pay_recon')
        self.assertEqual(self.uses(), ['redeemed'])

    def test_a_redeemed_use_stops_the_same_customer_using_the_code_again(self):
        data = self.pay()
        self.verify(data['gateway_order_id'], data['amount'])
        other = self.second_booking()
        resp = self.client.post('/customers/promo/validate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.promo_already_used, resp.json()['message'])

    def test_a_plain_payment_leaves_no_use_behind(self):
        resp = self._initiate()
        self.verify(resp.data['data']['gateway_order_id'], resp.data['data']['amount'])
        self.assertEqual(PromoRedemption.objects.count(), 0)


class ReleaseOnFailureTest(LifeCycleBase, TestCase):

    def test_a_gateway_that_does_not_confirm_the_payment_frees_the_use_and_the_code_works_again(self):
        data = self.pay()
        self._gateway_says_paid(data['gateway_order_id'], data['amount'], status='attempted')
        self.assertEqual(self._verify(data['gateway_order_id']).status_code, 400)
        self.assertEqual(self.uses(), ['released'])
        again = self.pay()
        self.assertNotEqual(again['payment_id'], data['payment_id'])
        self.assertEqual(self.uses(), ['released', 'reserved'])

    def test_a_bad_signature_frees_the_use(self):
        import razorpay
        data = self.pay()
        self.gateway.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad')
        self.assertEqual(self._verify(data['gateway_order_id']).status_code, 400)
        self.assertEqual(self.uses(), ['released'])

    def test_a_capture_that_cannot_be_applied_frees_the_use_and_is_refunded(self):
        data = self.pay()
        self.cancel()                                                     # the booking closes while the payment is on its way
        self.webhook(data['gateway_order_id'], data['amount'])
        payment = Payment.objects.get(payment_id=data['payment_id'])
        self.assertEqual((payment.status.name, self.uses()), ('refunded', ['released']))
        self.gateway.payment.refund.assert_called_once()

    def test_an_overpaying_capture_frees_the_use(self):
        data = self.pay()
        self.payment(amount='150.00', paid=True)                          # 150 + 1800 fits in 2000, but with the 200 discount it does not
        outcome = PaymentSettlementService.apply_solo(data['payment_id'], 'pay_x')
        self.assertEqual((outcome, self.uses()), (PaymentSettlementService.OVERPAID, ['released']))


class UnappliedCaptureTest(LifeCycleBase, TestCase):

    def test_the_use_is_freed_even_when_the_refund_has_not_gone_through_yet(self):
        data = self.pay()
        self.payment(amount='150.00', paid=True)                          # the capture would overpay the booking
        self.gateway.payment.refund.side_effect = Exception('gateway timeout')
        outcome = PaymentSettlementService.apply_solo(data['payment_id'], 'pay_x')
        payment = Payment.objects.get(payment_id=data['payment_id'])
        self.assertEqual((outcome, payment.status.name, payment.refund_requested_at is not None, self.uses()),
                         (PaymentSettlementService.OVERPAID, 'failed', True, ['released']))


class LateCaptureTest(LifeCycleBase, TestCase):
    """A payment that was replaced (its use released) can still be captured by the gateway: the discounted amount was paid,
    so the use is taken back and the booking is settled."""

    def test_a_replaced_attempt_that_is_captured_after_all_is_applied_and_its_use_taken_back(self):
        first = self.pay()
        replacement = self._initiate().data['data']                       # paying without a code replaces the promo attempt
        self.assertEqual(self.uses(), ['released'])
        self.assertEqual(self.webhook(first['gateway_order_id'], first['amount']).status_code, 200)
        self.assertEqual(self.uses(), ['redeemed'])
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))
        # the second order, paid as well, would overpay the booking and goes back to the customer
        self.verify(replacement['gateway_order_id'], replacement['amount'], payment_id='pay_second')
        self.assertEqual(Payment.objects.get(payment_id=replacement['payment_id']).status.name, 'refunded')
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))

    def test_the_use_is_taken_back_from_a_newer_reservation_of_the_same_code(self):
        first = self.pay()
        self.age(first['payment_id'])
        other = self.second_booking()
        newer = self._initiate_for(other)                                 # the abandoned attempt gives way to this one
        self.assertEqual(self.uses(), ['released', 'reserved'])
        self.webhook(first['gateway_order_id'], first['amount'])
        self.assertEqual(self.uses(), ['redeemed', 'released'])
        # the newer attempt can no longer use the code: its capture is refunded
        outcome = PaymentSettlementService.apply_solo(newer['payment_id'], 'pay_newer')
        self.assertEqual(outcome, PaymentSettlementService.PROMO_UNAVAILABLE)
        self.assertEqual(self.uses(), ['redeemed', 'released'])
        self.assertEqual(Payment.objects.get(payment_id=newer['payment_id']).status.name, 'refunded')

    def test_a_capture_whose_use_went_to_another_payment_first_is_refunded_not_discounted_twice(self):
        first = self.pay()
        self.age(first['payment_id'])
        other = self.second_booking()
        newer = self._initiate_for(other)
        outcome = PaymentSettlementService.apply_solo(newer['payment_id'], 'pay_newer')       # the newer one settles first
        self.assertEqual(outcome, PaymentSettlementService.APPLIED)
        self.assertEqual(self.uses(), ['released', 'redeemed'])
        late = PaymentSettlementService.apply_solo(first['payment_id'], 'pay_old')
        self.assertEqual(late, PaymentSettlementService.PROMO_UNAVAILABLE)
        self.assertEqual(self.uses(), ['released', 'redeemed'])
        old = Payment.objects.get(payment_id=first['payment_id'])
        self.assertEqual((old.status.name, old.refund_requested_at is not None), ('refunded', True))

    def _initiate_for(self, booking_id):
        resp = self.client.post('/customers/payments/initiate/', {'booking_id': booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']


class ReleaseOnCancelTest(LifeCycleBase, TestCase):

    def test_the_customer_cancelling_with_an_unpaid_attempt_frees_the_use(self):
        self.pay()
        self.assertEqual(self.cancel().status_code, 200)
        self.assertEqual(self.uses(), ['released'])

    def test_the_artist_cancelling_a_paid_booking_gives_the_use_back_with_the_refund(self):
        data = self.pay()
        self.verify(data['gateway_order_id'], data['amount'])             # an artist only sees a booking once it is paid
        resp = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'cancelled'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual((Payment.objects.get(payment_id=data['payment_id']).status.name, self.uses()), ('refunded', ['released']))

    def test_the_expiry_sweep_frees_the_use_of_an_unpaid_booking(self):
        self.pay()
        Booking.objects.filter(booking_id=self.booking_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(cancel_stale_pending_bookings(), 1)
        self.assertEqual(self.uses(), ['released'])

    def test_the_missed_booking_sweep_frees_the_use_of_an_unpaid_attempt(self):
        self.pay()
        Booking.objects.filter(booking_id=self.booking_id).update(booking_date=timezone.now().date() - timedelta(days=3))
        self.assertEqual(mark_missed_bookings(), 1)
        self.assertEqual(self.uses(), ['released'])

    def test_a_cancel_never_frees_the_use_of_a_payment_that_is_paid_before_its_refund(self):
        data = self.pay()
        Payment.mark_paid(payment_id=data['payment_id'], gateway_payment_id='pay_x', status_id=self.paid.status_id)    # a use never claimed
        PromoRedemption.release_unpaid_for_booking(self.booking_id)
        self.assertEqual(self.uses(), ['reserved'])

    def test_the_missed_booking_sweep_frees_the_use_once_the_refund_goes_through(self):
        data = self.pay()
        self.verify(data['gateway_order_id'], data['amount'])
        Booking.objects.filter(booking_id=self.booking_id).update(booking_date=timezone.now().date() - timedelta(days=3))
        self.assertEqual(mark_missed_bookings(), 1)
        from django.core.management import call_command
        from io import StringIO
        call_command('retry_refunds', stdout=StringIO())
        self.assertEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'refunded')
        self.assertEqual(self.uses(), ['released'])

    def test_a_paid_booking_that_is_cancelled_gives_the_use_back_with_the_refund(self):
        data = self.pay()
        self.verify(data['gateway_order_id'], data['amount'])
        self.assertEqual(self.cancel().status_code, 200)
        self.assertEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'refunded')
        self.assertEqual(self.uses(), ['released'])
        # the customer can use the code on another booking now
        other = self.second_booking()
        resp = self.client.post('/customers/promo/validate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_the_use_stays_until_a_failed_refund_goes_through_on_retry(self):
        from io import StringIO
        from django.core.management import call_command
        data = self.pay()
        self.verify(data['gateway_order_id'], data['amount'])
        self.gateway.payment.refund.side_effect = Exception('gateway timeout')
        self.cancel()
        self.assertEqual((Payment.objects.get(payment_id=data['payment_id']).status.name, self.uses()), ('paid', ['redeemed']))
        self.gateway.payment.refund.side_effect = None
        call_command('retry_refunds', stdout=StringIO())
        self.assertEqual((Payment.objects.get(payment_id=data['payment_id']).status.name, self.uses()), ('refunded', ['released']))

    def test_a_code_that_covered_everything_is_given_back_when_the_booking_is_cancelled(self):
        self.code('FREE', 100)
        data = self.pay('FREE')
        self.assertEqual(self.use_of(data['payment_id']), 'redeemed')
        self.assertEqual(self.cancel().status_code, 200)
        self.assertEqual(self.use_of(data['payment_id']), 'released')

    def test_a_cancel_does_not_touch_the_use_of_another_booking(self):
        data = self.pay()
        other = self.second_booking()
        resp = self.client.post('/customers/payments/initiate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 400)                          # one use per customer: the first still holds it
        self.cancel()
        self.assertEqual(self.uses(), ['released'])
        resp = self.client.post('/customers/payments/initiate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(self.uses(), ['released', 'reserved'])
        self.assertNotEqual(data['payment_id'], resp.data['data']['payment_id'])


class StaleReservationTest(LifeCycleBase, TestCase):

    def test_an_abandoned_attempt_stops_counting_after_the_pending_window(self):
        data = self.pay()
        self.assertEqual(len(PromoRedemption.stale_reservations()), 0)
        self.age(data['payment_id'])
        self.assertEqual(len(PromoRedemption.stale_reservations()), 1)

    def test_a_stale_reservation_does_not_block_the_customer_or_use_up_the_last_use(self):
        self.promo.max_redemptions = 1
        self.promo.save()
        data = self.pay()
        self.age(data['payment_id'])
        other = self.second_booking()
        resp = self.client.post('/customers/promo/validate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        clone = self.another_customer()
        self.assertEqual(self.promo.find_usable('SAVE10', 'customer', customer_id=clone.user_id).pk, self.promo.pk)

    def test_a_fresh_reservation_still_counts(self):
        self.promo.max_redemptions = 1
        self.promo.save()
        self.pay()
        clone = self.another_customer()
        with self.assertRaises(ValueError) as caught:
            self.promo.find_usable('SAVE10', 'customer', customer_id=clone.user_id)
        self.assertEqual(str(caught.exception), Constants.promo_fully_redeemed)

    def test_starting_a_payment_on_another_booking_frees_the_abandoned_attempts_use(self):
        first = self.pay()
        self.age(first['payment_id'])
        other = self.second_booking()
        resp = self.client.post('/customers/payments/initiate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(self.uses(), ['released', 'reserved'])

    def test_a_reservation_on_a_payment_that_is_not_pending_is_not_stale(self):
        data = self.pay()
        Payment.mark_paid(payment_id=data['payment_id'], gateway_payment_id='pay_x', status_id=self.paid.status_id)
        self.age(data['payment_id'])
        self.assertEqual(len(PromoRedemption.stale_reservations()), 0)

    def test_the_sweep_releases_only_stale_unpaid_reservations(self):
        stale = self.pay()
        self.age(stale['payment_id'])
        paid_customer = self.another_customer('+919200000051')
        paid_payment = self.payment(amount='1800.00', customer=paid_customer, paid=True)
        self.use(payment=paid_payment, customer=paid_customer, status='redeemed')
        fresh_customer = self.another_customer('+919200000052')
        self.use(payment=self.payment(amount='1800.00', customer=fresh_customer), customer=fresh_customer, status='reserved')
        self.assertEqual(release_stale_promo_reservations(), 1)
        self.assertEqual(self.uses(), ['released', 'redeemed', 'reserved'])
        self.assertEqual(release_stale_promo_reservations(), 0)                                # idempotent

    def test_the_artist_registration_uses_are_never_touched_by_the_sweep(self):
        self.assertEqual(release_stale_promo_reservations(), 0)
        self.assertEqual(PromoRedemption.stale_reservations().filter(artist__isnull=False).count(), 0)
