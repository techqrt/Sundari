"""Smoke test of the whole coin life cycle (credit, spend, fail, cancel and reverse, expire) through the real APIs and helpers. After every
step the three records of a wallet must agree: the stored balance, the sum of the ledger, and the coins left in unexpired batches.
Also: a balance that the batches do not back is never offered as a redemption and never spent, and says so."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CoinConfig, CoinTransaction, CustomerWallet, RedemptionTier
from sunndari_apps.wallet.tasks import expire_lapsed_coins
from tests.test_customers import (
    make_artist, make_booking, make_customer, make_location_type, make_package, make_sub_category, next_weekday,
    seed_payment_statuses,
)

INITIATE = '/customers/payments/initiate/'
CANCEL = '/customers/bookings/cancel/'
ELIGIBLE = '/customers/wallet/eligible_tiers/'


class WalletInvariantMixin:
    def assertWalletConsistent(self, customer_id, label=''):
        balance = CustomerWallet.objects.get(customer_id=customer_id).balance_coins
        ledger = CoinTransaction.objects.filter(wallet_id=customer_id).aggregate(total=Sum('coins'))['total'] or 0
        spendable = CustomerWallet.spendable_coins(customer_id)
        self.assertEqual((balance, ledger, spendable), (balance, balance, balance),
                         f'{label}: balance={balance} ledger={ledger} spendable batches={spendable}')


class SmokeBase(WalletInvariantMixin, TestCase):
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

    def make_booking(self, customer_phone, artist_phone, price=2000):
        client, customer = make_customer(phone_number=customer_phone)
        _, _, profile = make_artist(phone_number=artist_phone)
        package = make_package(profile, sub_category=make_sub_category(), price=price)
        booking = make_booking(customer, profile, package, make_location_type(), booking_date=next_weekday(2),
                               start_time='10:00:00', end_time='11:00:00')
        return client, customer, booking


class CoinLifeCycleSmokeTest(SmokeBase):

    def test_credit_spend_cancel_and_expire_keep_balance_ledger_and_batches_equal(self):
        client, customer, booking = self.make_booking('+919810000001', '+919810000002')
        cid = customer.user_id
        tier = RedemptionTier.objects.create(rupee_value='500.00')            # 5,000 coins

        CustomerWallet.credit(customer_id=cid, coins=3000, transaction_type='CASHBACK')
        CustomerWallet.credit(customer_id=cid, coins=4000, transaction_type='ADJUSTMENT')
        self.assertWalletConsistent(cid, 'after two credits')

        # Coins + cash: 5,000 coins drawn oldest batch first, ₹1,500 left to charge.
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertWalletConsistent(cid, 'after redeeming')
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 2000)

        # Cancelling gives the coins back as a new spendable batch.
        self.assertEqual(client.put(CANCEL, {'booking_id': booking.booking_id}, format='json').status_code, 200)
        self.assertWalletConsistent(cid, 'after cancelling')
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 7000)

        # A batch that lapses is swept out of the balance and the ledger together.
        # (the 3,000 cashback batch was used up first, so it is the 4,000 adjustment batch, 2,000 of it left, that lapses)
        CoinTransaction.objects.filter(wallet_id=cid, transaction_type='ADJUSTMENT').update(expires_at=timezone.now() - timedelta(days=1))
        self.assertEqual(CustomerWallet.spendable_coins(cid), 5000)            # the lapsed 2,000 can no longer be spent...
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 7000)   # ...though the balance still counts them
        expire_lapsed_coins()
        self.assertWalletConsistent(cid, 'after the expiry sweep')
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 5000)

    def test_a_refused_redemption_changes_nothing(self):
        client, customer, booking = self.make_booking('+919810000003', '+919810000004')
        cid = customer.user_id
        tier = RedemptionTier.objects.create(rupee_value='500.00')
        CustomerWallet.credit(customer_id=cid, coins=100, transaction_type='CASHBACK')
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertWalletConsistent(cid, 'after a refused redemption')
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 100)
        self.assertEqual(Payment.objects.get(booking_id=booking.booking_id).status.name, 'failed')

    def test_coins_that_cover_the_whole_booking_settle_it_and_leave_the_exact_remainder(self):
        client, customer, booking = self.make_booking('+919810000005', '+919810000006', price=500)
        cid = customer.user_id
        tier = RedemptionTier.objects.create(rupee_value='500.00')            # 5,000 coins
        CustomerWallet.credit(customer_id=cid, coins=12894, transaction_type='CASHBACK')
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data['data']['fully_covered_by_coins'])
        self.assertEqual(Payment.objects.get(booking_id=booking.booking_id).status.name, 'paid')
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 12894 - 5000)
        self.assertEqual(CoinTransaction.objects.filter(wallet_id=cid, transaction_type='REDEMPTION').count(), 1)
        self.assertWalletConsistent(cid, 'after a fully covered payment')

    def test_the_reported_case_a_big_balance_backed_by_batches_redeems_the_50000_coin_tier(self):
        CoinConfig.objects.filter(pk=1).update(coin_value_rupees='0.01')       # ₹500 tier = 50,000 coins, as in production
        client, customer, booking = self.make_booking('+919810000007', '+919810000008', price=500)
        cid = customer.user_id
        tier = RedemptionTier.objects.create(rupee_value='500.00')
        self.assertEqual(tier.coin_cost, 50000)
        CustomerWallet.credit(customer_id=cid, coins=128948, transaction_type='CASHBACK')
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid).balance_coins, 78948)
        self.assertWalletConsistent(cid, 'after the 50,000-coin redemption')


class UnspendableBalanceTest(SmokeBase):
    """A balance with no unexpired batch behind it (edited by hand, or lapsed and not yet swept) cannot be spent."""

    def setup_wallet(self, backed=28948, stray=100000):
        client, customer, booking = self.make_booking('+919810000011', '+919810000012', price=2000)
        cid = customer.user_id
        CustomerWallet.credit(customer_id=cid, coins=backed, transaction_type='CASHBACK')
        CustomerWallet.objects.filter(customer_id=cid).update(balance_coins=backed + stray)     # coins no batch backs
        return client, cid, booking

    def test_spendable_coins_counts_only_unexpired_batches(self):
        _, cid, _ = self.setup_wallet()
        CustomerWallet.credit(customer_id=cid, coins=500, transaction_type='ADJUSTMENT')
        CoinTransaction.objects.filter(wallet_id=cid, transaction_type='ADJUSTMENT').update(expires_at=timezone.now() - timedelta(days=1))
        self.assertEqual(CustomerWallet.spendable_coins(cid), 28948)
        self.assertEqual(CustomerWallet.spendable_coins(987654), 0)                      # no wallet at all

    def test_the_tier_list_offers_only_what_the_batches_can_pay_for(self):
        client, customer, booking = self.make_booking('+919810000013', '+919810000014', price=5000)
        cid = customer.user_id
        RedemptionTier.objects.create(rupee_value='1000.00')                              # 10,000 coins
        RedemptionTier.objects.create(rupee_value='3000.00')                              # 30,000 coins
        CustomerWallet.credit(customer_id=cid, coins=12000, transaction_type='CASHBACK')
        CustomerWallet.objects.filter(customer_id=cid).update(balance_coins=112000)       # the stored balance claims far more
        response = client.get(ELIGIBLE, {'booking_id': booking.booking_id})
        self.assertEqual({str(item['rupeeValue']) for item in response.data['data']}, {'1000.00'})

    def test_paying_with_an_unbacked_balance_is_refused_with_its_own_message_and_changes_nothing(self):
        client, cid, booking = self.setup_wallet()
        tier = RedemptionTier.objects.create(rupee_value='2000.00')                       # 20,000 coins; 28,948 are backed, 128,948 claimed
        ok = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(ok.status_code, 201)                                             # backed coins do pay
        client2, customer2, booking2 = self.make_booking('+919810000015', '+919810000016', price=2000)
        cid2 = customer2.user_id
        CustomerWallet.credit(customer_id=cid2, coins=5000, transaction_type='CASHBACK')
        CustomerWallet.objects.filter(customer_id=cid2).update(balance_coins=105000)      # 100,000 not backed
        before = list(CoinTransaction.objects.filter(wallet_id=cid2).values_list('remaining_coins', flat=True))
        response = client2.post(INITIATE, {'booking_id': booking2.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.coins_not_spendable, str(response.data))
        self.assertNotIn('Insufficient', str(response.data))
        self.assertEqual(list(CoinTransaction.objects.filter(wallet_id=cid2).values_list('remaining_coins', flat=True)), before)   # rolled back
        self.assertEqual(CustomerWallet.objects.get(customer_id=cid2).balance_coins, 105000)
        self.assertEqual(Payment.objects.get(booking_id=booking2.booking_id).status.name, 'failed')

    def test_a_balance_below_the_cost_still_says_insufficient(self):
        client, customer, booking = self.make_booking('+919810000017', '+919810000018', price=2000)
        tier = RedemptionTier.objects.create(rupee_value='500.00')
        CustomerWallet.credit(customer_id=customer.user_id, coins=100, transaction_type='CASHBACK')
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Insufficient coin balance', str(response.data))

    def test_exactly_enough_coins_and_zero_coins(self):
        client, customer, booking = self.make_booking('+919810000019', '+919810000020', price=2000)
        tier = RedemptionTier.objects.create(rupee_value='500.00')
        self.assertEqual(client.get(ELIGIBLE, {'booking_id': booking.booking_id}).data['data'], [])        # no wallet yet
        CustomerWallet.credit(customer_id=customer.user_id, coins=tier.coin_cost, transaction_type='CASHBACK')
        self.assertEqual(len(client.get(ELIGIBLE, {'booking_id': booking.booking_id}).data['data']), 1)    # exactly the cost
        response = client.post(INITIATE, {'booking_id': booking.booking_id, 'redemption_tier_id': tier.tier_id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(CustomerWallet.objects.get(customer_id=customer.user_id).balance_coins, 0)
