"""The artist's answer about the rest of an advance-payment booking, and what depends on it.

The service ends with the artist asking the customer for the balance. Before the service can be completed the artist says
whether it was received. Either answer lets the service complete (a Yes records the money as a balance payment the artist
declared, a No leaves it owed); a No may later become a Yes, a Yes is final. The cashback is given only once the balance is
received. The artist's word is recorded as exactly that: a declaration, never a gateway-verified payment."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models.balance_declaration import BookingBalanceDeclaration
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.payments.models import Payment


def balance_due(booking_id: int, total) -> Decimal:
    """What is still owed on the booking: its total minus what has been settled (never stored, never negative)."""
    return max(Decimal(total) - Decimal(Payment.total_settled_for_booking(booking_id)), Decimal('0'))


def answer_still_needed(booking_id: int):
    """The amount the artist still has to answer for before completing the service, or None when nothing is needed: the booking
    is not an advance booking, was already answered, or the customer has already paid everything."""
    row = Booking.objects.filter(booking_id=booking_id).values(
        'payment_option', 'balance_status', 'total_amount',
    ).first()
    if not row or row['payment_option'] != 'advance' or row['balance_status'] is not None:
        return None
    due = balance_due(booking_id, row['total_amount'])
    return due if due > 0 else None


def cashback_allowed(booking_id: int) -> bool:
    """Cashback is given on a full-payment booking as always. On an advance booking it waits until the balance is received (or
    was paid online): a booking the customer has not finished paying for earns none yet."""
    row = Booking.objects.filter(booking_id=booking_id).values(
        'payment_option', 'balance_status', 'total_amount',
    ).first()
    if not row or row['payment_option'] != 'advance':
        return True
    return row['balance_status'] == 'received' or balance_due(booking_id, row['total_amount']) <= 0


def _commission_on_balance(booking: Booking, due) -> Decimal:
    """The commission on the declared balance is what is left of the commission quoted for the whole booking after the
    payments already made. Working it out again as a percentage of the balance would round a second time and could leave the
    booking a paisa off the commission it was quoted."""
    if booking.platform_fee is not None:
        taken = Payment.objects.filter(booking_id=booking.booking_id, status__name='paid').aggregate(
            total=Sum('commission_amount'))['total'] or Decimal('0')
        return min(max(booking.platform_fee - taken, Decimal('0')), due)
    rate = booking.commission_rate if booking.commission_rate is not None else booking.artist.commission_rate
    return round(due * rate / 100, 2)


def confirm(booking_id: int, artist_id: int, user_id: int, received: bool) -> dict:
    """Records the artist's answer. Returns {'changed': bool}: asking again for the answer already given changes and records
    nothing (a retry after a lost reply is safe)."""
    from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
    from sunndari_apps.wallet.models.customer_wallet import CustomerWallet

    with transaction.atomic():
        booking = Booking.objects.select_for_update().select_related('status', 'artist').filter(booking_id=booking_id).first()
        if not booking or booking.artist_id != artist_id:
            raise ValueError(Constants.booking_not_found)
        if booking.payment_option != 'advance':
            raise ValueError(Constants.balance_not_applicable)

        # A repeat of the answer already given is answered with the same result, whatever the booking's state now.
        if booking.balance_status == ('received' if received else 'not_received'):
            return {'changed': False}
        if booking.balance_status == 'received':
            raise ValueError(Constants.balance_already_received)
        # The first answer is given while the service is in progress, before it can be completed. A No that is later changed
        # to a Yes (the customer paid afterwards) may also be recorded once the service is complete.
        late_yes = booking.status.name == 'completed' and booking.balance_status == 'not_received' and received
        if booking.status.name != 'in_progress' and not late_yes:
            raise ValueError(Constants.balance_confirm_not_allowed)

        due = balance_due(booking.booking_id, booking.total_amount)
        if due <= 0:
            raise ValueError(Constants.balance_nothing_due)

        now = timezone.now()
        BookingBalanceDeclaration.objects.create(booking=booking, declared_by_id=user_id, received=received, amount=due)
        booking.balance_status = 'received' if received else 'not_received'
        booking.balance_confirmed_at = now
        booking.balance_confirmed_by_id = user_id
        booking.save(update_fields=['balance_status', 'balance_confirmed_at', 'balance_confirmed_by', 'updated_at'])

        if received:
            commission = _commission_on_balance(booking, due)
            Payment.record_declared_balance(
                booking_id=booking.booking_id, customer_id=booking.customer_id, artist_id=booking.artist_id,
                amount=due, commission_amount=commission, artist_payout_amount=due - commission,
                status_id=PaymentStatus.objects.get(name='paid').status_id,
            )
            # The cashback was held back while the balance was open. If the service was completed in the meantime it is
            # due now, once.
            if booking.status.name == 'completed' and not CoinTransaction.objects.filter(
                booking_id=booking.booking_id, transaction_type='CASHBACK',
            ).exists():
                CustomerWallet.award_cashback(
                    customer_id=booking.customer_id, booking_id=booking.booking_id, service_amount=booking.total_amount,
                )
    return {'changed': True}
