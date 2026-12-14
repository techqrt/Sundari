"""Task 4 of the Customer promo codes: starting a booking payment with a promo code (POST /customers/payments/initiate/ with
promo_code). The server works the discount out again, under a lock, whatever the app showed; the cash charged is the booking's total
minus the discount; the code is reserved for the payment (it is counted as used only when the payment is paid, which is the next
task); the artist's commission and payout stay on the full price; a code that covers the whole booking completes with no
gateway order; and the cases a promo is not allowed in (advance plan, a part amount, coins, a code covering a whole group) are refused."""
from datetime import timedelta
from decimal import Decimal

import razorpay
from django.test import TestCase
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from tests.test_customer_promo_quote import PromoFixture

D = Decimal
GROUP = '/customers/payments/initiate_group/'


class InitiateWithPromoTest(PromoFixture, TestCase):

    def pay(self, code='SAVE10', **extra):
        return self._initiate(promo_code=code, **extra)

    def refused(self, resp, message):
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(message, resp.json()['message'])

    def payments(self):
        return Payment.objects.filter(booking_id=self.booking_id).order_by('payment_id')

    # ── the amounts ──────────────────────────────────────────────────────────────────────────────
    def test_the_gateway_is_asked_for_the_discounted_amount_only(self):
        resp = self.pay()
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual((data['amount'], data['currency'], data['promo_code'], data['discount_amount'], data['payable_amount'],
                          data['fully_covered_by_promo']), (180000, 'INR', 'SAVE10', '200.00', '1800.00', False))
        self.assertEqual(self.gateway.order.create.call_args.kwargs['data']['amount'], 180000)
        payment = self.payments().get()
        self.assertEqual((payment.amount, payment.status.name, payment.payment_type, payment.gateway, payment.gateway_order_id),
                         (D('1800.00'), 'pending', 'full', 'razorpay', data['gateway_order_id']))

    def test_the_artists_commission_and_payout_stay_on_the_full_price(self):
        self.pay()
        payment = self.payments().get()
        rate = Booking_rate(self.booking_id)
        expected = round(D('2000.00') * rate / 100, 2)
        self.assertEqual((payment.commission_amount, payment.artist_payout_amount), (expected, D('2000.00') - expected))

    def test_a_use_is_reserved_for_the_payment_and_nothing_is_settled_yet(self):
        self.pay()
        redemption = PromoRedemption.objects.get()
        self.assertEqual((redemption.status, redemption.customer_id, redemption.payment_id, redemption.discount_amount, redemption.promo_id),
                         ('reserved', self.customer.user_id, self.payments().get().payment_id, D('200.00'), self.promo.pk))
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_the_app_cannot_set_the_amounts(self):
        resp = self.pay(discount_amount='1999.00', payable_amount='1.00', discountPercent='99', total_amount='5')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual((resp.data['data']['discount_amount'], resp.data['data']['amount']), ('200.00', 180000))

    def test_the_code_is_read_in_any_case_and_the_percent_comes_from_the_stored_code(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(discount_percent=D('25.00'))
        resp = self.pay('  save10 ')
        self.assertEqual((resp.data['data']['discount_amount'], resp.data['data']['amount']), ('500.00', 150000))

    # ── paying it ────────────────────────────────────────────────────────────────────────────────
    def test_a_booking_paid_with_a_code_is_settled_and_cannot_be_paid_again(self):
        order_id = self.pay().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, 180000)
        self.assertEqual(self._verify(order_id).status_code, 200)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))
        again = self._initiate()
        self.refused(again, Constants.payment_already_completed)
        accepted = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(accepted.status_code, 200, accepted.content)

    def test_a_payment_of_the_wrong_amount_is_not_accepted_for_a_promo_order(self):
        order_id = self.pay().data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, 200000)                                   # the full price, not the discounted order
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    # ── a code that covers everything ────────────────────────────────────────────────────────────
    def test_a_full_discount_settles_the_booking_with_no_gateway_order(self):
        self.code('FREE', 100)
        before = Notification.objects.filter(user_id=self.profile.user_id).count()
        resp = self.pay('FREE')
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual((data['amount'], data['fully_covered_by_promo'], data['discount_amount'], data['payable_amount']),
                         (0, True, '2000.00', '0.00'))
        self.gateway.order.create.assert_not_called()
        payment = self.payments().get()
        self.assertEqual((payment.status.name, payment.gateway, payment.amount, payment.gateway_order_id), ('paid', 'promo', D('0.00'), None))
        self.assertEqual(PromoRedemption.objects.get().status, 'redeemed')
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))
        self.assertGreater(Notification.objects.filter(user_id=self.profile.user_id).count(), before)     # the artist is told
        self.refused(self._initiate(), Constants.payment_already_completed)

    # ── a second tap, a different code, no code ──────────────────────────────────────────────────
    def test_the_same_code_again_returns_the_open_order(self):
        first = self.pay()
        second = self.pay('save10')
        self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(second.data['data']['gateway_order_id'], first.data['data']['gateway_order_id'])
        self.assertEqual((self.payments().count(), PromoRedemption.objects.count()), (1, 1))
        self.assertEqual(self.gateway.order.create.call_count, 1)

    def test_a_different_code_replaces_the_open_attempt_and_frees_the_first_code(self):
        self.code('BIG', 25)
        first = self.pay().data['data']
        second = self.pay('BIG')
        self.assertEqual(second.status_code, 201, second.content)
        self.assertEqual(second.data['data']['amount'], 150000)
        old = Payment.objects.get(payment_id=first['payment_id'])
        self.assertEqual(old.status.name, 'failed')
        by_code = {r.promo.code: r.status for r in PromoRedemption.objects.select_related('promo')}
        self.assertEqual(by_code, {'SAVE10': 'released', 'BIG': 'reserved'})
        self.assertEqual(self.payments().filter(status__name='pending').count(), 1)

    def test_paying_without_a_code_after_a_promo_attempt_replaces_it(self):
        first = self.pay().data['data']
        resp = self._initiate()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.data['data']['amount'], 200000)
        self.assertEqual(Payment.objects.get(payment_id=first['payment_id']).status.name, 'failed')
        self.assertEqual(PromoRedemption.objects.get().status, 'released')

    def test_a_code_after_a_plain_attempt_replaces_it(self):
        plain = self._initiate().data['data']
        resp = self.pay()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(Payment.objects.get(payment_id=plain['payment_id']).status.name, 'failed')
        self.assertEqual(self.payments().filter(status__name='pending').count(), 1)

    def test_a_plain_payment_without_any_code_is_exactly_as_before(self):
        resp = self._initiate()
        self.assertEqual(resp.status_code, 201)
        self.assertEqual((resp.data['data']['amount'], 'promo_code' in resp.data['data']), (200000, False))
        self.assertEqual(self._initiate().status_code, 200)                         # the old "same order again" behaviour
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_an_attempt_still_waiting_for_its_gateway_order_is_not_replaced_by_a_second_tap(self):
        first = self.pay().data['data']
        Payment.objects.filter(payment_id=first['payment_id']).update(gateway_order_id='PENDING-inflight')     # order not made yet
        self.refused(self.pay(), Constants.payment_in_progress)
        self.assertEqual((self.payments().count(), PromoRedemption.objects.get().status), (1, 'reserved'))

    def test_an_attempt_that_never_got_its_gateway_order_is_replaced_once_it_is_old(self):
        first = self.pay().data['data']
        Payment.objects.filter(payment_id=first['payment_id']).update(
            gateway_order_id='PENDING-died', created_at=timezone.now() - timedelta(minutes=5))
        resp = self.pay()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(Payment.objects.get(payment_id=first['payment_id']).status.name, 'failed')
        self.assertEqual(self.payments().filter(status__name='pending').count(), 1)

    def test_an_attempt_that_spent_coins_is_not_replaced(self):
        from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
        from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
        plain = self._initiate().data['data']
        wallet = CustomerWallet.objects.get_or_create(customer_id=self.customer.user_id)[0]
        CoinTransaction.objects.create(
            wallet=wallet, booking_id=self.booking_id, payment_id=plain['payment_id'], transaction_type='REDEMPTION',
            coins=-100, balance_after=0, rupee_equivalent=D('50.00'))
        self.refused(self.pay(), Constants.payment_in_progress)
        self.assertEqual(Payment.objects.get(payment_id=plain['payment_id']).status.name, 'pending')
        self.assertEqual(PromoRedemption.objects.count(), 0)

    # ── when the gateway fails ───────────────────────────────────────────────────────────────────
    def test_a_gateway_failure_frees_the_code_and_leaves_a_failed_payment(self):
        working = self.gateway.order.create.side_effect
        self.gateway.order.create.side_effect = razorpay.errors.GatewayError('down')
        resp = self.pay()
        self.refused(resp, 'Unable to initiate payment')
        self.assertEqual(self.payments().get().status.name, 'failed')
        self.assertEqual(PromoRedemption.objects.get().status, 'released')
        self.gateway.order.create.side_effect = working
        retry = self.pay()
        self.assertEqual(retry.status_code, 201, retry.content)                     # the code can be used again at once

    # ── what is refused, and nothing is left behind ──────────────────────────────────────────────
    def test_the_refusals(self):
        self.refused(self.pay('NOPE'), Constants.promo_invalid)
        self.refused(self.pay(redemption_tier_id=1), Constants.promo_with_coins)
        self.refused(self.pay(amount='500.00'), Constants.promo_whole_booking_only)
        self.refused(self.pay(payment_type='advance'), Constants.promo_whole_booking_only)
        self.assertEqual((Payment.objects.count(), PromoRedemption.objects.count()), (0, 0))

    def test_an_advance_booking_is_refused(self):
        self.set_booking(payment_option='advance', advance_amount=D('400.00'))
        self.refused(self.pay(), Constants.promo_advance_booking)
        self.assertEqual((Payment.objects.count(), PromoRedemption.objects.count()), (0, 0))

    def test_a_part_paid_or_closed_booking_is_refused(self):
        self.payment(amount='500.00', paid=True)
        self.refused(self.pay(), Constants.promo_not_applicable_booking)
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_a_code_the_customer_already_holds_on_another_booking_is_refused(self):
        other = self.second_booking()
        self.assertEqual(self._initiate(booking_id=other, promo_code='SAVE10').status_code, 201)
        self.refused(self.pay(), Constants.promo_already_used)
        self.assertEqual(PromoRedemption.objects.count(), 1)

    def test_a_code_with_no_uses_left_is_refused(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=1)
        stranger = self.another_customer()
        other = self.second_booking()
        self.use(customer=stranger, payment=self.payment(other, customer=stranger))
        self.refused(self.pay(), Constants.promo_fully_redeemed)
        self.assertEqual(self.payments().count(), 0)

    def test_an_artist_code_is_not_a_customer_code(self):
        PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)
        self.refused(self.pay('ARTISTONLY'), Constants.promo_invalid)

    def test_only_the_customers_own_booking_can_be_paid(self):
        from tests.test_customers import make_client
        resp = make_client(self.another_customer()).post(
            '/customers/payments/initiate/', {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.refused(resp, Constants.booking_not_found)
        self.assertEqual(Payment.objects.count(), 0)

    def test_a_group_checkout_with_a_code_that_covers_everything_is_refused(self):
        self.code('FREE100', 100)
        other = self.second_booking()
        resp = self.client.post(GROUP, {'booking_ids': [self.booking_id, other], 'promo_code': 'FREE100'}, format='json')
        self.refused(resp, Constants.promo_group_covers_all)
        self.assertEqual((Payment.objects.count(), PromoRedemption.objects.count()), (0, 0))

    def test_a_blank_code_means_no_code(self):
        resp = self._initiate(promo_code='   ')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual((resp.data['data']['amount'], PromoRedemption.objects.count()), (200000, 0))


def Booking_rate(booking_id):
    from sunndari_apps.customers.models import Booking
    return Booking.objects.values_list('commission_rate', flat=True).get(booking_id=booking_id)
