"""Rebuilds how many coins each batch should have left, by replaying the wallet's ledger, and (only when asked) corrects the batches that
differ. A batch's `remaining_coins` is what debit() spends from; if it drifts from the ledger (a batch emptied with no ledger row behind
it), the customer's balance says one thing and what they can spend says another.

It changes only `remaining_coins`. It never touches the balance and never writes a ledger row, and it refuses a wallet whose balance and
ledger already disagree (those coins have no record, which is a decision for a person, not something to replay)."""
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
from sunndari_apps.wallet.models.customer_wallet import CustomerWallet


class ReplayError(Exception):
    pass


def replay_remaining(customer_id: int) -> dict:
    """{batch transaction_id: coins that batch should have left}, from the ledger alone, in the order debit() would have drawn them
    (oldest batch first, only batches not yet expired at the moment of the debit)."""
    rows = CoinTransaction.objects.filter(wallet_id=customer_id).order_by('created_at', 'transaction_id')
    batches = {}
    for row in rows:
        if row.coins > 0 and row.transaction_type in CoinTransaction.BATCH_TRANSACTION_TYPES:
            batches[row.transaction_id] = {'order': (row.created_at, row.transaction_id), 'expires_at': row.expires_at, 'remaining': row.coins}
        elif row.transaction_type == 'EXPIRY':
            batch = batches.get(row.reference_transaction_id)
            if batch is None or batch['remaining'] < -row.coins:
                raise ReplayError(f'expiry row {row.transaction_id} does not match its batch')
            batch['remaining'] += row.coins
        elif row.coins < 0:
            needed = -row.coins
            for batch in sorted(batches.values(), key=lambda b: b['order']):
                if needed <= 0:
                    break
                if batch['remaining'] <= 0 or batch['expires_at'] is None or batch['expires_at'] <= row.created_at:
                    continue
                take = min(batch['remaining'], needed)
                batch['remaining'] -= take
                needed -= take
            if needed > 0:
                raise ReplayError(f'debit row {row.transaction_id} cannot be covered by the batches before it')
        else:
            raise ReplayError(f'row {row.transaction_id} ({row.transaction_type}, {row.coins}) is of a kind the replay does not know')
    return {transaction_id: batch['remaining'] for transaction_id, batch in batches.items()}


def reconcile_wallet(customer_id: int, apply: bool = False) -> dict:
    """Compares each batch with the replay. With apply=False nothing is written. Returns what was found:
    {'customer_id', 'status': 'ok' | 'fixed' | 'would_fix' | 'skipped', 'reason', 'changes': [(batch id, type, now, should be)]}"""
    result = {'customer_id': customer_id, 'status': 'ok', 'reason': '', 'changes': []}
    with transaction.atomic():
        wallet = CustomerWallet.objects.select_for_update().filter(customer_id=customer_id).first()
        if wallet is None:
            return {**result, 'status': 'skipped', 'reason': 'no wallet'}
        ledger = CoinTransaction.objects.filter(wallet_id=customer_id).aggregate(total=Sum('coins'))['total'] or 0
        if ledger != wallet.balance_coins:
            return {**result, 'status': 'skipped',
                    'reason': f'balance {wallet.balance_coins} does not match the ledger {ledger}: those coins have no record, decide separately'}
        try:
            expected = replay_remaining(customer_id)
        except ReplayError as error:
            return {**result, 'status': 'skipped', 'reason': f'the ledger cannot be replayed ({error})'}
        # Whatever the replay says must add up to the balance, or something else is wrong and nothing is written.
        if sum(expected.values()) != wallet.balance_coins:
            return {**result, 'status': 'skipped',
                    'reason': f'the replay leaves {sum(expected.values())} coins, not the balance {wallet.balance_coins}'}
        batches = list(CoinTransaction.objects.select_for_update().filter(wallet_id=customer_id, transaction_id__in=expected.keys()))
        for batch in batches:
            should_be = expected[batch.transaction_id]
            if (batch.remaining_coins or 0) != should_be:
                result['changes'].append((batch.transaction_id, batch.transaction_type, batch.remaining_coins or 0, should_be))
                if apply:
                    CoinTransaction.objects.filter(pk=batch.pk).update(remaining_coins=should_be)
    if result['changes']:
        result['status'] = 'fixed' if apply else 'would_fix'
    return result


def spendable_report(customer_id: int) -> tuple:
    wallet = CustomerWallet.objects.filter(customer_id=customer_id).first()
    return (wallet.balance_coins if wallet else 0, CustomerWallet.spendable_coins(customer_id))
