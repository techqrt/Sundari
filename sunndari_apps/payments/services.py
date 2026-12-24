import logging
from django.db import transaction
from django.utils import timezone

from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.artists.models.promo_code import PromoRedemption
from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.booking_alerts import notify_artist_booking_paid
from sunndari_apps.customers.slot_rules import booking_conflicts
from sunndari_apps.payments.models import Payment, PaymentOrder

logger = logging.getLogger(__name__)


class PaymentSettlementService:
    """Single place that decides what a payment the gateway has captured means for its booking.

    Three things reach this point and must all behave identically: the customer app's /verify/ call, the
    gateway's signed webhook, and the reconciliation job that polls the gateway for payments neither of
    those reported. Keeping the rule in one spot is what makes them safe to run in any order, any number of
    times (every method is idempotent).

    The rule: a capture is applied to its booking only while the booking is still active and the payment
    does not overpay it. Anything else is money the gateway holds but the platform cannot use, so it is
    recorded as an owed refund (never kept, never merely logged) and refunded straight away; the
    retry_owed_refunds job finishes the job if the gateway call fails."""

    APPLIED = 'applied'
    OVERPAID = 'overpaid'
    BOOKING_CLOSED = 'booking_closed'
    SLOT_TAKEN = 'slot_taken'
    CUSTOMER_GONE = 'customer_gone'  # the customer deleted their account while this payment was on its way
    ARTIST_GONE = 'artist_gone'      # the artist deleted their account while this payment was on its way
    PROMO_UNAVAILABLE = 'promo_unavailable'  # its promo use was given to a payment that settled first: this one is refunded
    COINS_RETURNED = 'coins_returned'  # the coins spent with this attempt were given back when a newer attempt replaced it: the cash is refunded
    UNAPPLIED = 'unapplied'          # already recorded as unapplied (a replay): nothing more to do

    REFUND_OUTCOMES = (OVERPAID, BOOKING_CLOSED, SLOT_TAKEN, ARTIST_GONE, CUSTOMER_GONE, PROMO_UNAVAILABLE, COINS_RETURNED)

    @staticmethod
    def _decide(payment: Payment, booking: Booking) -> str:
        if booking.status.name not in Booking.ACTIVE_STATUSES:
            return PaymentSettlementService.BOOKING_CLOSED
        # An attempt whose coins were already given back (a newer attempt replaced it) must not also settle the booking when its
        # cash turns up late: the customer would have the coins and the value both. Its cash is refunded instead.
        from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
        if CoinTransaction.objects.filter(
            payment_id=payment.payment_id, transaction_type='REDEMPTION', reversals__isnull=False,
        ).exists():
            return PaymentSettlementService.COINS_RETURNED
        # A request nobody can accept any more (the artist's account is switched off) must not keep the customer's money:
        # it is refunded now, not left to wait for a booking time that will pass unanswered.
        if booking.status.name == 'pending' and not ArtistProfile.objects.filter(
            artist_id=booking.artist_id, user__is_active=True,
        ).exists():
            return PaymentSettlementService.ARTIST_GONE
        # The same for a customer who left: nobody is there to use the booking, so the money goes straight back.
        if booking.status.name == 'pending' and not User.objects.filter(user_id=booking.customer_id, is_active=True).exists():
            return PaymentSettlementService.CUSTOMER_GONE
        redemption = PromoRedemption.objects.filter(payment_id=payment.payment_id).first()
        # The discount of a promo payment is value too: counted with its cash, so it cannot be applied on top of money that
        # already covers the booking.
        discount = redemption.discount_amount if redemption is not None and redemption.discount_amount else 0
        if Payment.total_settled_for_booking(payment.booking_id) + payment.amount + discount > booking.total_amount:
            return PaymentSettlementService.OVERPAID
        # The customer's one use of the code was already finalised on another payment (this attempt had been replaced and
        # that one was paid first): the discount cannot be honoured twice, so this capture is refunded.
        if redemption is not None and redemption.status != 'redeemed':
            blocking = PromoRedemption.blocking_use_of_other_payment(redemption)
            if blocking is not None and blocking.status == 'redeemed':
                return PaymentSettlementService.PROMO_UNAVAILABLE
        # An unpaid booking does not hold its slot, so someone else may have paid for it first. The
        # first payment wins; this one is refunded.
        if (
            booking.status.name == 'pending'
            and Payment.total_settled_for_booking(payment.booking_id) == 0
            and booking_conflicts(booking)
        ):
            return PaymentSettlementService.SLOT_TAKEN
        return PaymentSettlementService.APPLIED

    @staticmethod
    def message_for(outcome: str) -> str:
        from sunndari.constants import Constants
        return {
            PaymentSettlementService.OVERPAID: Constants.payment_overpaid,
            PaymentSettlementService.SLOT_TAKEN: Constants.payment_slot_taken,
            PaymentSettlementService.ARTIST_GONE: Constants.payment_artist_cannot_accept,
            PaymentSettlementService.PROMO_UNAVAILABLE: Constants.payment_promo_unavailable,
            PaymentSettlementService.COINS_RETURNED: Constants.payment_coins_returned,
        }.get(outcome, Constants.payment_booking_closed)

    @staticmethod
    def _reason(outcome: str, booking_status: str) -> str:
        if outcome == PaymentSettlementService.OVERPAID:
            return 'Overpayment: captured by the gateway but exceeds the booking total; refund owed'
        if outcome == PaymentSettlementService.PROMO_UNAVAILABLE:
            return 'The promo code use was already taken by another payment before this one completed; refund owed'
        if outcome == PaymentSettlementService.COINS_RETURNED:
            return 'The coins spent with this attempt were returned when a newer attempt replaced it; the cash is refunded'
        if outcome == PaymentSettlementService.CUSTOMER_GONE:
            return 'The customer account was deleted before this payment was captured; refund owed'
        if outcome == PaymentSettlementService.ARTIST_GONE:
            return 'The artist account was deleted before this payment was captured; refund owed'
        if outcome == PaymentSettlementService.SLOT_TAKEN:
            return 'Time slot was taken by another booking before this payment completed; refund owed'
        return f"Booking was '{booking_status}' when the payment was captured; refund owed"

    @staticmethod
    def _return_coins(payment_id: int) -> None:
        """A payment whose cash is being refunded did not settle its booking, so the coins spent with it go back too (once: a redemption
        that was already reversed, for example by a cancellation, is skipped). Runs inside the caller's transaction."""
        from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
        from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
        for transaction_id in list(CoinTransaction.objects.filter(
            payment_id=payment_id, transaction_type='REDEMPTION', reversals__isnull=True,
        ).values_list('transaction_id', flat=True)):
            CustomerWallet.reverse_redemption(redemption_transaction_id=transaction_id)

    @staticmethod
    def _apply_one(payment: Payment, booking: Booking, gateway_payment_id: str, paid_status_id: int, failed_status_id: int) -> str:
        """Caller holds the payment and booking row locks."""
        if payment.status.name == 'paid':
            return PaymentSettlementService.APPLIED
        if payment.status.name in ('refunded', 'partially_refunded') or payment.refund_requested_at is not None:
            return PaymentSettlementService.UNAPPLIED
        outcome = PaymentSettlementService._decide(payment, booking)
        if outcome == PaymentSettlementService.APPLIED:
            Payment.mark_paid(payment_id=payment.payment_id, gateway_payment_id=gateway_payment_id, status_id=paid_status_id)
            PromoRedemption.claim_for_payment(payment.payment_id)
        else:
            Payment.mark_unapplied_capture(
                payment_id=payment.payment_id, gateway_payment_id=gateway_payment_id, status_id=failed_status_id,
                failure_reason=PaymentSettlementService._reason(outcome, booking.status.name),
            )
            PaymentSettlementService._return_coins(payment.payment_id)
            logger.warning(
                'Captured payment %s (gateway %s) not applied to booking %s: %s',
                payment.payment_id, gateway_payment_id, payment.booking_id, outcome,
            )
        return outcome

    @staticmethod
    def refund_unapplied(payment_ids: list) -> None:
        """Starts the refund of captures that were not applied. Runs outside any transaction because it
        calls the gateway; a failure is recorded on the payment and retried by the scheduled job."""
        refunded_status = PaymentStatus.objects.get(name='refunded')
        for payment in Payment.objects.select_related('status').filter(payment_id__in=payment_ids):
            Payment.refund_payment(payment, refunded_status.status_id)

    @staticmethod
    def apply_solo(payment_id: int, gateway_payment_id: str) -> str:
        paid_status = PaymentStatus.objects.get(name='paid')
        failed_status = PaymentStatus.objects.get(name='failed')
        with transaction.atomic():
            payment = Payment.objects.select_for_update().select_related('status').get(payment_id=payment_id)
            booking = Booking.objects.select_for_update().select_related('status').get(booking_id=payment.booking_id)
            outcome = PaymentSettlementService._apply_one(
                payment, booking, gateway_payment_id, paid_status.status_id, failed_status.status_id,
            )
        if outcome in PaymentSettlementService.REFUND_OUTCOMES:
            PaymentSettlementService.refund_unapplied([payment_id])
        elif outcome == PaymentSettlementService.APPLIED:
            notify_artist_booking_paid(Payment.objects.values_list('booking_id', flat=True).get(payment_id=payment_id))
        return outcome

    @staticmethod
    def apply_group(order_id: int, gateway_payment_id: str) -> dict:
        """One gateway transaction pays several bookings, so each booking is judged on its own: those
        that can take their payment keep it, the rest are refunded (a partial refund of the shared gateway
        payment). The order is paid if at least one booking took its share, failed if none did."""
        paid_status = PaymentStatus.objects.get(name='paid')
        failed_status = PaymentStatus.objects.get(name='failed')
        outcomes = {}
        with transaction.atomic():
            order = PaymentOrder.objects.select_for_update().select_related('status').get(order_id=order_id)
            if order.status.name == 'paid':
                return {payment_id: PaymentSettlementService.APPLIED for payment_id in
                        Payment.objects.filter(order_id=order_id).values_list('payment_id', flat=True)}
            for payment in Payment.objects.select_for_update().select_related('status').filter(order_id=order_id).order_by('payment_id'):
                booking = Booking.objects.select_for_update().select_related('status').get(booking_id=payment.booking_id)
                outcomes[payment.payment_id] = PaymentSettlementService._apply_one(
                    payment, booking, gateway_payment_id, paid_status.status_id, failed_status.status_id,
                )
            any_applied = PaymentSettlementService.APPLIED in outcomes.values()
            order.gateway_payment_id = gateway_payment_id
            order.status_id = paid_status.status_id if any_applied else failed_status.status_id
            order.paid_at = timezone.now() if any_applied else None
            order.failure_reason = None if any_applied else 'Captured by the gateway but not applied to any booking; refund owed'
            order.save()
        unapplied = [pid for pid, outcome in outcomes.items()
                     if outcome in PaymentSettlementService.REFUND_OUTCOMES]
        if unapplied:
            PaymentSettlementService.refund_unapplied(unapplied)
        for payment_id, outcome in outcomes.items():
            if outcome == PaymentSettlementService.APPLIED:
                notify_artist_booking_paid(Payment.objects.values_list('booking_id', flat=True).get(payment_id=payment_id))
        return outcomes
