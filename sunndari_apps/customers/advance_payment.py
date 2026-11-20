"""The 20% advance-payment option: what the online part is, what a booking on that plan may be asked to pay, and how
much has to be settled before the artist can accept it. Every amount is worked out here on the server from the
booking's own total; nothing the app sends decides it."""
from decimal import Decimal, ROUND_HALF_UP

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.customers.models.booking import Booking

# The gateway does not take an order below one rupee.
MINIMUM_ADVANCE = Decimal('1.00')


def advance_amount_for(total) -> Decimal | None:
    """The online part of a booking of this total, or None when the option cannot be offered: the part would come to less
    than the gateway's minimum or to the whole total (which is also what a percentage of 0, below 0 or 100 and over gives, so
    a misconfigured percentage turns the option off rather than breaking a booking)."""
    percent = Configurations.advance_payment_percent
    total = Decimal(total)
    amount = (total * percent / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return amount if MINIMUM_ADVANCE <= amount < total else None


def payment_fields(booking) -> dict:
    """paymentOption / advanceAmount / balanceAmount as the booking-create response shows them (balance is the part
    handed to the artist at the end; null on a full-payment booking)."""
    advance = booking.advance_amount if booking.payment_option == 'advance' else None
    return {
        'paymentOption': booking.payment_option,
        'advanceAmount': None if advance is None else f'{advance:.2f}',
        'balanceAmount': None if advance is None else f'{booking.total_amount - advance:.2f}',
    }


def amount_needed_to_confirm(booking_id: int, total):
    """What must be settled before the artist may accept: the advance for an advance booking, the whole total otherwise."""
    row = Booking.objects.filter(booking_id=booking_id).values('payment_option', 'advance_amount').first()
    if row and row['payment_option'] == 'advance' and row['advance_amount'] is not None:
        return row['advance_amount']
    return total


def initiate_terms(booking_id: int, already_settled, requested_amount, requested_type):
    """(amount, payment_type) for a payment on this booking. A full-payment booking is untouched: whatever the app asked
    for goes through the existing checks. An advance booking whose advance is not yet settled can only be asked for what
    is still owed of the advance, and the app may not name any other figure; once the advance is settled, paying the rest
    online is possible only when the app asks for a 'balance' payment."""
    row = Booking.objects.filter(booking_id=booking_id).values('payment_option', 'advance_amount').first()
    if not row or row['payment_option'] != 'advance' or row['advance_amount'] is None:
        return requested_amount, requested_type
    if already_settled < row['advance_amount']:
        due_now = row['advance_amount'] - already_settled
        if requested_amount is not None and requested_amount != due_now:
            raise ValueError(Constants.advance_amount_fixed)
        return due_now, 'advance'
    # The advance is paid. What is left goes to the artist after the service, so a request that merely repeats the advance
    # (a resend, a second tap) must not quietly open an order for it: paying the rest online has to be asked for by name.
    if requested_type != 'balance':
        raise ValueError(Constants.advance_already_paid)
    return requested_amount, 'balance'
