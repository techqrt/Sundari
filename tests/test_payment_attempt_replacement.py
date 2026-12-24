"""A new payment attempt on a booking replaces earlier ones that can no longer be completed.
G1: an abandoned attempt that spent coins gives them back when a newer attempt starts, and if its cash still turns up late it is refunded
(never settled on top of the returned coins). G2: a coin payment is no longer blocked by the customer's own earlier cash-only attempt."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.payments.models import Payment
from sunndari_apps.payments.services import PaymentSettlementService
from sunndari_apps.wallet.models import CoinConfig, CoinTransaction, CustomerWallet, RedemptionTier
from tests.test_customers import (
    make_artist, make_booking, make_customer, make_location_type, make_package, make_sub_category, next_weekday, seed_payment_statuses,
)

INITIATE = '/customers/payments/initiate/'
CANCEL = '/customers/bookings/cancel/'


class AttemptBase(TestCase):
    def setUp(self):
        CoinConfig.objects.create(coin_value_rupees='0.10')
        seed_payment_statuses()
        patcher = patch('sunndari_apps.payments.views.initiate_payment.RazorpayGateway.get_client')
        get_client = patcher.start()
        self.addCleanup(patcher.stop)
        gateway = MagicMock()
        gateway.order.create.side_effect = lambda data: {
            'id': f"order_{data['receipt']}", 'amount': data['amount'], 'currency': data['currency'], 'status': 'created'}
        get_client.return_value = gateway
        self.client_, self.customer = make_customer(phone_number='+919830000001')
        _, _, profile = make_artist(phone_number='+919830000002')
        package = make_package(profile, sub_category=make_sub_category(), price=2000)
        self.booking = make_booking(self.customer, profile, package, make_location_type(), booking_date=next_weekday(2),
                                    start_time='10:00:00', end_time='11:00:00')
        self.tier = RedemptionTier.objects.create(rupee_value='500.00')            # 5,000 coins
        self.cid = self.customer.user_id
        CustomerWallet.credit(customer_id=self.cid, coins=12000, transaction_type='CASHBACK')

    def initiate(self, **extra):
        return self.client_.post(INITIATE, {'booking_id': self.booking.booking_id, **extra}, format='json')

    def coins(self):
        return CustomerWallet.objects.get(customer_id=self.cid).balance_coins

    def assertConsistent(self):
        ledger = CoinTransaction.objects.filter(wallet_id=self.cid).aggregate(total=Sum('coins'))['total']
        self.assertEqual((self.coins(), CustomerWallet.spendable_coins(self.cid)), (ledger, ledger))

    def age(self, payment_id, minutes=60):
        Payment.objects.filter(payment_id=payment_id).update(created_at=timezone.now() - timedelta(minutes=minutes))

    def unreversed_redemptions(self):
        return CoinTransaction.objects.filter(
            booking_id=self.booking.booking_id, transaction_type='REDEMPTION', reversals__isnull=True).count()


class AbandonedCoinAttemptTest(AttemptBase):

    def test_retrying_with_coins_after_the_window_returns_the_first_attempts_coins(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.assertEqual(self.coins(), 7000)
        self.age(first)
        second = self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(self.coins(), 7000)                                   # 5,000 returned, 5,000 spent again: one redemption's worth
        self.assertEqual(self.unreversed_redemptions(), 1)
        self.assertEqual(Payment.objects.get(payment_id=first).status.name, 'failed')
        self.assertEqual(Payment.objects.get(payment_id=second.data['data']['payment_id']).status.name, 'pending')
        self.assertConsistent()

    def test_retrying_with_cash_only_after_the_window_also_returns_the_coins(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.age(first)
        self.assertEqual(self.initiate().status_code, 201)
        self.assertEqual(self.coins(), 12000)
        self.assertEqual(self.unreversed_redemptions(), 0)
        self.assertConsistent()

    def test_an_attempt_still_inside_the_window_is_not_touched(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        response = self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('in progress', str(response.data))
        self.assertEqual(Payment.objects.get(payment_id=first).status.name, 'pending')
        self.assertEqual(self.coins(), 7000)                                   # not debited a second time
        self.assertEqual(self.unreversed_redemptions(), 1)

    def test_a_late_capture_on_the_replaced_attempt_is_refunded_not_settled(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.age(first)
        self.initiate(redemption_tier_id=self.tier.tier_id)
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None) as refund:
            outcome = PaymentSettlementService.apply_solo(payment_id=first, gateway_payment_id='pay_late')
        self.assertEqual(outcome, PaymentSettlementService.COINS_RETURNED)
        refund.assert_called_once()
        payment = Payment.objects.get(payment_id=first)
        self.assertEqual(payment.status.name, 'refunded')
        self.assertEqual(Payment.total_settled_for_booking(self.booking.booking_id), 0)       # the booking is not settled by it
        self.assertEqual(self.coins(), 7000)                                   # coins unchanged by the capture
        self.assertConsistent()

    def test_the_message_for_that_outcome_is_the_replaced_attempt_one(self):
        self.assertEqual(PaymentSettlementService.message_for(PaymentSettlementService.COINS_RETURNED), Constants.payment_coins_returned)

    def test_cancelling_afterwards_does_not_return_the_same_coins_twice(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.age(first)
        self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(self.client_.put(CANCEL, {'booking_id': self.booking.booking_id}, format='json').status_code, 200)
        self.assertEqual(self.coins(), 12000)                                  # everything is back once, not 17,000
        self.assertEqual(CoinTransaction.objects.filter(wallet_id=self.cid, transaction_type='REVERSAL').count(), 2)
        self.assertConsistent()

    def test_another_customers_or_bookings_attempts_are_left_alone(self):
        other_client, other = make_customer(phone_number='+919830000003')
        _, _, other_profile = make_artist(phone_number='+919830000004')
        other_package = make_package(other_profile, sub_category=make_sub_category(), price=2000)
        other_booking = make_booking(other, other_profile, other_package, make_location_type(), booking_date=next_weekday(2),
                                     start_time='12:00:00', end_time='13:00:00')
        CustomerWallet.credit(customer_id=other.user_id, coins=12000, transaction_type='CASHBACK')
        theirs = other_client.post(INITIATE, {'booking_id': other_booking.booking_id, 'redemption_tier_id': self.tier.tier_id}, format='json').data['data']['payment_id']
        self.age(theirs)
        mine = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.age(mine)
        self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(Payment.objects.get(payment_id=theirs).status.name, 'pending')
        self.assertEqual(CustomerWallet.objects.get(customer_id=other.user_id).balance_coins, 7000)

    def test_a_replaced_attempt_that_is_being_paid_normally_still_settles_when_nothing_replaced_it(self):
        first = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        outcome = PaymentSettlementService.apply_solo(payment_id=first, gateway_payment_id='pay_ok')
        self.assertEqual(outcome, PaymentSettlementService.APPLIED)
        self.assertEqual(Payment.objects.get(payment_id=first).status.name, 'paid')


class CashThenCoinsTest(AttemptBase):

    def test_a_coin_payment_is_not_blocked_by_the_customers_own_open_cash_attempt(self):
        cash = self.initiate().data['data']['payment_id']
        response = self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Payment.objects.get(payment_id=cash).status.name, 'failed')
        self.assertEqual(self.coins(), 7000)
        self.assertConsistent()

    def test_a_cash_attempt_of_the_same_amount_is_still_reused_not_replaced(self):
        first = self.initiate()
        second = self.initiate()
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data['data']['payment_id'], first.data['data']['payment_id'])

    def test_a_cash_attempt_still_being_created_is_not_replaced(self):
        cash = self.initiate().data['data']['payment_id']
        Payment.objects.filter(payment_id=cash).update(gateway_order_id='PENDING-abc')
        response = self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Payment.objects.get(payment_id=cash).status.name, 'pending')
        self.assertEqual(self.coins(), 12000)

    def test_the_old_cash_order_paid_after_the_coin_payment_is_refunded_as_an_overpayment(self):
        cash = self.initiate().data['data']['payment_id']
        coin_payment = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_coin')
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None):
            outcome = PaymentSettlementService.apply_solo(payment_id=cash, gateway_payment_id='pay_old_cash')
        self.assertEqual(outcome, PaymentSettlementService.OVERPAID)
        self.assertEqual(Payment.objects.get(payment_id=coin_payment).status.name, 'paid')

    def test_a_cash_attempt_for_a_different_amount_is_not_replaced(self):
        from decimal import Decimal
        cash = self.initiate().data['data']['payment_id']
        Payment.objects.filter(payment_id=cash).update(amount=Decimal('700.00'))
        self.initiate(redemption_tier_id=self.tier.tier_id)
        self.assertEqual(Payment.objects.get(payment_id=cash).status.name, 'pending')


class RefundedCaptureReturnsCoinsTest(AttemptBase):
    """A capture refunded because it could not settle the booking (overpaid, booking closed, slot taken ...) gives back the coins spent with it."""

    def test_an_overpaid_coin_attempt_gets_its_coins_back_when_its_cash_is_refunded(self):
        cash = self.initiate().data['data']['payment_id']                          # full ₹2,000 cash attempt
        coin_payment = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']   # replaces it: ₹1,500 + 5,000 coins
        self.assertEqual(self.coins(), 7000)
        # The customer had already paid the first order in the gateway: it settles the booking...
        PaymentSettlementService.apply_solo(payment_id=cash, gateway_payment_id='pay_first')
        self.assertEqual(Payment.objects.get(payment_id=cash).status.name, 'paid')
        # ...so the coin attempt's capture would overpay it and is refunded, and its coins return with it.
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None):
            outcome = PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_second')
        self.assertEqual(outcome, PaymentSettlementService.OVERPAID)
        self.assertEqual(self.coins(), 12000)
        self.assertEqual(self.unreversed_redemptions(), 0)
        self.assertConsistent()

    def test_a_replayed_capture_does_not_return_the_coins_twice(self):
        cash = self.initiate().data['data']['payment_id']
        coin_payment = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        PaymentSettlementService.apply_solo(payment_id=cash, gateway_payment_id='pay_first')
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None):
            PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_second')
            PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_second')
        self.assertEqual(self.coins(), 12000)
        self.assertEqual(CoinTransaction.objects.filter(wallet_id=self.cid, transaction_type='REVERSAL').count(), 1)
        self.assertConsistent()

    def test_a_closed_booking_returns_the_coins_exactly_once_with_the_cancellation(self):
        coin_payment = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.client_.put(CANCEL, {'booking_id': self.booking.booking_id}, format='json')       # cancelling already returns the coins
        self.assertEqual(self.coins(), 12000)
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None):
            outcome = PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_late')
        self.assertEqual(outcome, PaymentSettlementService.BOOKING_CLOSED)
        self.assertEqual(self.coins(), 12000)                                      # not 17,000
        self.assertConsistent()

    def test_a_payment_that_settles_normally_keeps_its_coins_spent(self):
        coin_payment = self.initiate(redemption_tier_id=self.tier.tier_id).data['data']['payment_id']
        self.assertEqual(PaymentSettlementService.apply_solo(payment_id=coin_payment, gateway_payment_id='pay_ok'), PaymentSettlementService.APPLIED)
        self.assertEqual(self.coins(), 7000)
        self.assertEqual(self.unreversed_redemptions(), 1)

    def test_a_group_order_whose_first_booking_is_not_applied_gets_its_coins_back(self):
        from sunndari_apps.payments.models import PaymentOrder
        self.initiate_group = '/customers/payments/initiate_group/'
        with patch('sunndari_apps.payments.views.initiate_group_payment.RazorpayGateway.get_client') as get_client:
            get_client.return_value.order.create.side_effect = lambda data: {
                'id': f"order_{data['receipt']}", 'amount': data['amount'], 'currency': data['currency'], 'status': 'created'}
            _, _, profile = make_artist(phone_number='+919830000010')
            second = make_booking(self.customer, profile, make_package(profile, sub_category=make_sub_category(), price=1500),
                                  make_location_type(), booking_date=next_weekday(3), start_time='10:00:00', end_time='11:00:00')
            response = self.client_.post(self.initiate_group, {
                'booking_ids': [self.booking.booking_id, second.booking_id], 'redemption_tier_id': self.tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        order_id = response.data['data']['order_id']
        self.assertEqual(self.coins(), 7000)
        # The first booking was cancelled before the group's cash arrived; the second one still takes its share.
        from sunndari_apps.core.models.booking_status import BookingStatus
        from sunndari_apps.customers.models.booking import Booking
        Booking.objects.filter(booking_id=self.booking.booking_id).update(status=BookingStatus.objects.get(name='expired') if BookingStatus.objects.filter(name='expired').exists() else BookingStatus.objects.get(name='cancelled'))
        with patch('sunndari_apps.payments.models.Payment._refund_at_gateway', return_value=None):
            outcomes = PaymentSettlementService.apply_group(order_id=order_id, gateway_payment_id='pay_group')
        first_payment = Payment.objects.get(order_id=order_id, booking_id=self.booking.booking_id)
        self.assertEqual(outcomes[first_payment.payment_id], PaymentSettlementService.BOOKING_CLOSED)
        self.assertEqual(self.coins(), 12000)
        self.assertConsistent()
