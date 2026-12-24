"""reconcile_wallet_batches: rebuilds each batch's remaining coins from the ledger (the case of wallet 33: the ledger and balance say
128,948, the batches hold 28,948). Dry run writes nothing; apply changes only remaining_coins of the one wallet named, never the balance or
the ledger; a wallet whose balance and ledger disagree is left alone; a second run finds nothing."""
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Sum
from django.test import TestCase

from sunndari_apps.wallet.models import CoinConfig, CoinTransaction, CustomerWallet, RedemptionTier
from sunndari_apps.wallet.reconcile import reconcile_wallet
from tests.test_customers import make_user


def ledger_rows(cid):
    return list(CoinTransaction.objects.filter(wallet_id=cid).order_by('transaction_id').values_list('transaction_id', 'transaction_type', 'coins', 'balance_after'))


class ReconcileBase(TestCase):
    def setUp(self):
        CoinConfig.objects.create(coin_value_rupees='0.01')
        self.cid = make_user('+919820000001', 'customer', 'Wallet 33 shape').user_id
        # The history of wallet 33, in miniature: two big credits and small ones, a 50,000 redemption that was reversed, then more cashback.
        for coins in (33000, 93800, 170, 140, 600, 550, 330):
            CustomerWallet.credit(customer_id=self.cid, coins=coins, transaction_type='CASHBACK')
        redemption = CustomerWallet.debit(customer_id=self.cid, coins=50000, transaction_type='REDEMPTION')
        CustomerWallet.reverse_redemption(redemption.transaction_id)
        for coins in (330, 28):
            CustomerWallet.credit(customer_id=self.cid, coins=coins, transaction_type='CASHBACK')
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 128948)
        self.healthy = {t: r for t, r in CoinTransaction.objects.filter(wallet_id=self.cid).values_list('transaction_id', 'remaining_coins')}
        # What production shows: 100,000 coins missing from the batches, balance and ledger untouched.
        olds = list(CoinTransaction.objects.filter(wallet_id=self.cid, transaction_type='CASHBACK').order_by('transaction_id').values_list('transaction_id', flat=True)[:7])
        CoinTransaction.objects.filter(transaction_id__in=olds).update(remaining_coins=0)
        reversal = CoinTransaction.objects.get(wallet_id=self.cid, transaction_type='REVERSAL')
        CoinTransaction.objects.filter(pk=reversal.pk).update(remaining_coins=28590)
        self.broken = {t: r for t, r in CoinTransaction.objects.filter(wallet_id=self.cid).values_list('transaction_id', 'remaining_coins')}
        self.ledger_before = ledger_rows(self.cid)
        self.balance_before = CustomerWallet.objects.get(customer_id=self.cid).balance_coins



class ReconcileTest(ReconcileBase):
    def test_the_broken_state_is_what_production_shows(self):
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 28948)
        self.assertEqual(self.balance_before, 128948)

    def test_dry_run_reports_the_fix_and_writes_nothing(self):
        result = reconcile_wallet(self.cid, apply=False)
        self.assertEqual(result['status'], 'would_fix')
        self.assertEqual(sum(should - now for _, _, now, should in result['changes']), 100000)
        self.assertEqual({t: r for t, r in CoinTransaction.objects.filter(wallet_id=self.cid).values_list('transaction_id', 'remaining_coins')}, self.broken)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 28948)

    def test_apply_restores_exactly_what_the_ledger_implies_and_nothing_else(self):
        result = reconcile_wallet(self.cid, apply=True)
        self.assertEqual(result['status'], 'fixed')
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 128948)
        self.assertEqual(CustomerWallet.objects.get(customer_id=self.cid).balance_coins, self.balance_before)    # balance untouched
        self.assertEqual(ledger_rows(self.cid), self.ledger_before)                                            # no ledger row added or changed
        batches = {t: r for t, r in CoinTransaction.objects.filter(wallet_id=self.cid).values_list('transaction_id', 'remaining_coins')}
        # The 33,000 batch was legitimately used by the redemption that was then reversed into the new 50,000 batch, so it stays at 0.
        first = CoinTransaction.objects.filter(wallet_id=self.cid, coins=33000).get()
        self.assertEqual(batches[first.transaction_id], 0)
        self.assertEqual(batches[CoinTransaction.objects.get(wallet_id=self.cid, transaction_type='REVERSAL').transaction_id], 50000)
        self.assertEqual(batches[CoinTransaction.objects.get(wallet_id=self.cid, coins=93800).transaction_id], 76800)

    def test_a_second_run_finds_nothing_to_do(self):
        reconcile_wallet(self.cid, apply=True)
        self.assertEqual(reconcile_wallet(self.cid, apply=True)['status'], 'ok')
        self.assertEqual(reconcile_wallet(self.cid, apply=False)['changes'], [])

    def test_after_the_repair_the_50000_coin_tier_can_be_redeemed(self):
        reconcile_wallet(self.cid, apply=True)
        tier = RedemptionTier.objects.create(rupee_value='500.00')
        self.assertEqual(tier.coin_cost, 50000)
        CustomerWallet.debit(customer_id=self.cid, coins=tier.coin_cost, transaction_type='REDEMPTION', rupee_equivalent=tier.rupee_value)
        self.assertEqual(CustomerWallet.objects.get(customer_id=self.cid).balance_coins, 78948)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 78948)

    def test_a_wallet_whose_balance_disagrees_with_its_ledger_is_left_alone_even_when_applying(self):
        other = make_user('+919820000002', 'customer', 'Wallet 4 shape').user_id
        CustomerWallet.credit(customer_id=other, coins=400, transaction_type='CASHBACK')
        CustomerWallet.objects.filter(customer_id=other).update(balance_coins=30700)
        result = reconcile_wallet(other, apply=True)
        self.assertEqual(result['status'], 'skipped')
        self.assertIn('no record', result['reason'])
        self.assertEqual(CustomerWallet.objects.get(customer_id=other).balance_coins, 30700)
        self.assertEqual(CustomerWallet.spendable_coins(other), 400)

    def test_a_ledger_that_cannot_be_replayed_is_left_alone(self):
        other = make_user('+919820000003', 'customer', 'Odd ledger').user_id
        CustomerWallet.credit(customer_id=other, coins=100, transaction_type='CASHBACK')
        wallet = CustomerWallet.objects.get(customer_id=other)
        CoinTransaction.objects.create(wallet=wallet, transaction_type='REDEMPTION', coins=-500, balance_after=0)   # spends more than any batch held
        CustomerWallet.objects.filter(customer_id=other).update(balance_coins=-400 + 400)
        result = reconcile_wallet(other, apply=True)
        self.assertEqual(result['status'], 'skipped')

    def test_a_wallet_with_no_row_is_skipped(self):
        self.assertEqual(reconcile_wallet(987654, apply=True)['status'], 'skipped')

    def test_a_healthy_wallet_is_ok(self):
        other = make_user('+919820000004', 'customer', 'Healthy').user_id
        CustomerWallet.credit(customer_id=other, coins=1000, transaction_type='CASHBACK')
        CustomerWallet.debit(customer_id=other, coins=300, transaction_type='REDEMPTION')
        self.assertEqual(reconcile_wallet(other, apply=True)['status'], 'ok')


class CommandTest(ReconcileBase):
    def run_command(self, *args):
        out = StringIO()
        call_command('reconcile_wallet_batches', *args, stdout=out)
        return out.getvalue()

    def test_default_is_a_dry_run_over_every_wallet(self):
        output = self.run_command()
        self.assertIn('DRY RUN', output)
        self.assertIn(f'customer {self.cid}: balance=128948 spendable before=28948 after=28948 -> would_fix', output)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 28948)

    def test_apply_needs_one_customer(self):
        with self.assertRaises(CommandError):
            self.run_command('--apply')
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 28948)

    def test_apply_for_one_customer_repairs_only_that_wallet(self):
        other = make_user('+919820000005', 'customer', 'Other').user_id
        CustomerWallet.credit(customer_id=other, coins=700, transaction_type='CASHBACK')
        CoinTransaction.objects.filter(wallet_id=other).update(remaining_coins=0)         # also drifted, but not named
        output = self.run_command('--apply', '--customer-id', str(self.cid))
        self.assertIn('APPLYING', output)
        self.assertIn('spendable before=28948 after=128948 -> fixed', output)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 128948)
        self.assertEqual(CustomerWallet.spendable_coins(other), 0)                          # untouched
