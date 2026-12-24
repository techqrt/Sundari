from django.core.management.base import BaseCommand, CommandError

from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
from sunndari_apps.wallet.reconcile import reconcile_wallet, spendable_report


class Command(BaseCommand):
    help = (
        "Checks that what each customer can spend (the coins left in their batches) matches their ledger, and shows what a repair would "
        "change. By default NOTHING is written (a dry run). --apply corrects only the batches' remaining coins of the one wallet named "
        "with --customer-id: never the balance, never a ledger row. A wallet whose balance and ledger already disagree is reported and "
        "left alone. Safe to run again: a second run finds nothing to change."
    )

    def add_arguments(self, parser):
        parser.add_argument('--customer-id', type=int, help='Only this customer (required with --apply).')
        parser.add_argument('--apply', action='store_true', help='Write the corrections. Without it, only report.')

    def handle(self, *args, **options):
        customer_id, apply = options['customer_id'], options['apply']
        if apply and customer_id is None:
            raise CommandError('--apply needs --customer-id: a repair is made for one wallet at a time.')
        ids = [customer_id] if customer_id is not None else list(CustomerWallet.objects.order_by('customer_id').values_list('customer_id', flat=True))
        self.stdout.write(f"{'APPLYING' if apply else 'DRY RUN (nothing is written)'} for {len(ids)} wallet(s)")
        for cid in ids:
            before = spendable_report(cid)
            result = reconcile_wallet(cid, apply=apply)
            after = spendable_report(cid)
            self.stdout.write(f"customer {cid}: balance={before[0]} spendable before={before[1]} after={after[1]} -> {result['status']}"
                              + (f" ({result['reason']})" if result['reason'] else ''))
            for batch_id, kind, now, should_be in result['changes']:
                self.stdout.write(f"    batch {batch_id} ({kind}): remaining {now} -> {should_be}")
