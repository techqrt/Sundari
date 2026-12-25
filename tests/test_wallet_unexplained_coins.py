"""record_unexplained_wallet_coins: wallets 4 and 46 in production hold coins the ledger never recorded. The command writes them into the
ledger as one spendable ADJUSTMENT batch; the balance never changes; a dry run writes nothing; it refuses unsafe wallets; a second run does nothing."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models import Sum
from django.test import TestCase
from django.utils import timezone

from sunndari_apps.wallet.models import CoinConfig, CoinTransaction, CustomerWallet
from sunndari_apps.wallet.reconcile import record_unexplained_coins
from tests.test_customers import make_user


def run(*args):
    out = StringIO()
    call_command('record_unexplained_wallet_coins', *args, stdout=out)
    return out.getvalue()


class UnexplainedCoinsTest(TestCase):
    def setUp(self):
        CoinConfig.objects.create(coin_value_rupees='0.01')
        self.cid = make_user('+919820000004', 'customer', 'Wallet 4 shape').user_id
        CustomerWallet.credit(customer_id=self.cid, coins=400, transaction_type='CASHBACK')
        CustomerWallet.objects.filter(customer_id=self.cid).update(balance_coins=30700)    # 30,300 coins with no record

    def ledger(self):
        return CoinTransaction.objects.filter(wallet_id=self.cid).aggregate(t=Sum('coins'))['t']

    def balance(self):
        return CustomerWallet.objects.get(customer_id=self.cid).balance_coins

    def test_dry_run_writes_nothing(self):
        text = run('--customer-id', str(self.cid), '--expiry-days', '365')
        self.assertIn('would_record', text)
        self.assertEqual(self.ledger(), 400)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 400)

    def test_apply_records_one_spendable_adjustment_and_keeps_the_balance(self):
        text = run('--customer-id', str(self.cid), '--expiry-days', '365', '--apply')
        self.assertIn('recorded', text)
        row = CoinTransaction.objects.get(wallet_id=self.cid, transaction_type='ADJUSTMENT')
        self.assertEqual((row.coins, row.remaining_coins, row.balance_after), (30300, 30300, 30700))
        self.assertAlmostEqual((row.expires_at - timezone.now()).days, 364, delta=1)
        self.assertEqual(self.balance(), 30700)
        self.assertEqual(self.ledger(), 30700)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 30700)

    def test_the_coins_can_really_be_spent_afterwards(self):
        run('--customer-id', str(self.cid), '--expiry-days', '365', '--apply')
        CustomerWallet.debit(customer_id=self.cid, coins=30000, transaction_type='REDEMPTION')
        self.assertEqual(self.balance(), 700)
        self.assertEqual(CustomerWallet.spendable_coins(self.cid), 700)

    def test_a_second_run_does_nothing(self):
        run('--customer-id', str(self.cid), '--expiry-days', '365', '--apply')
        text = run('--customer-id', str(self.cid), '--expiry-days', '365', '--apply')
        self.assertIn('-> ok', text)
        self.assertEqual(CoinTransaction.objects.filter(wallet_id=self.cid, transaction_type='ADJUSTMENT').count(), 1)

    def test_a_ledger_higher_than_the_balance_is_refused(self):
        CustomerWallet.objects.filter(customer_id=self.cid).update(balance_coins=100)
        result = record_unexplained_coins(self.cid, 365, apply=True)
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(self.balance(), 100)
        self.assertEqual(self.ledger(), 400)

    def test_batches_that_do_not_match_the_ledger_are_refused(self):
        CoinTransaction.objects.filter(wallet_id=self.cid).update(remaining_coins=0)
        result = record_unexplained_coins(self.cid, 365, apply=True)
        self.assertEqual(result['status'], 'skipped')
        self.assertIn('reconcile_wallet_batches', result['reason'])
        self.assertFalse(CoinTransaction.objects.filter(wallet_id=self.cid, transaction_type='ADJUSTMENT').exists())

    def test_an_agreeing_wallet_is_left_alone(self):
        CustomerWallet.objects.filter(customer_id=self.cid).update(balance_coins=400)
        self.assertEqual(record_unexplained_coins(self.cid, 365, apply=True)['status'], 'ok')
        self.assertEqual(CoinTransaction.objects.filter(wallet_id=self.cid).count(), 1)

    def test_expiry_days_and_customer_id_are_required(self):
        with self.assertRaises(CommandError):
            call_command('record_unexplained_wallet_coins', '--customer-id', str(self.cid))
        with self.assertRaises(CommandError):
            run('--customer-id', str(self.cid), '--expiry-days', '0')
        with self.assertRaises(CommandError):
            run('--customer-id', '999999', '--expiry-days', '30')

    def test_the_reconcile_command_is_happy_with_the_result(self):
        run('--customer-id', str(self.cid), '--expiry-days', '365', '--apply')
        out = StringIO()
        call_command('reconcile_wallet_batches', '--customer-id', str(self.cid), stdout=out)
        self.assertIn('-> ok', out.getvalue())
