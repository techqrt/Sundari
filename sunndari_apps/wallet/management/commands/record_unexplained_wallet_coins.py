from django.core.management.base import BaseCommand, CommandError

from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
from sunndari_apps.wallet.reconcile import record_unexplained_coins, spendable_report


class Command(BaseCommand):
    help = (
        "For one wallet whose balance is higher than its ledger (coins with no record), writes the missing coins into the ledger as a single "
        "ADJUSTMENT credit that is also a spendable batch. The balance is NOT changed. By default NOTHING is written (a dry run); --apply "
        "writes it. Needs --customer-id and --expiry-days. Refuses if the ledger is higher than the balance or the batches do not match the "
        "ledger yet (run reconcile_wallet_batches first). Safe to run again: a second run finds the wallet in agreement and does nothing."
    )

    def add_arguments(self, parser):
        parser.add_argument('--customer-id', type=int, required=True)
        parser.add_argument('--expiry-days', type=int, required=True, help='Days from now until the new batch expires.')
        parser.add_argument('--apply', action='store_true', help='Write the ADJUSTMENT row. Without it, only report.')

    def handle(self, *args, **options):
        cid, days, apply = options['customer_id'], options['expiry_days'], options['apply']
        if days <= 0:
            raise CommandError('--expiry-days must be a positive number.')
        if not CustomerWallet.objects.filter(customer_id=cid).exists():
            raise CommandError(f'customer {cid} has no wallet.')
        self.stdout.write(f"{'APPLYING' if apply else 'DRY RUN (nothing is written)'} for customer {cid}")
        before = spendable_report(cid)
        result = record_unexplained_coins(cid, days, apply=apply)
        after = spendable_report(cid)
        self.stdout.write(f"customer {cid}: balance={before[0]} spendable before={before[1]} after={after[1]} -> {result['status']}"
                          + (f" ({result['reason']})" if result['reason'] else ''))
        if result['status'] in ('would_record', 'recorded'):
            self.stdout.write(f"    ADJUSTMENT +{result['coins']} coins, expires in {days} days")
