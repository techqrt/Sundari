"""A customer's promo code on a booking payment: what the code takes off and what is left to pay. Every amount is worked
out here on the server from the booking's own total and the stored code; nothing the app sends decides it. This only
works a quote out (nothing is recorded): the code is reserved when the payment is started and counted as used only when the
payment is paid."""
from sunndari.constants import Constants
from sunndari_apps.artists.models.promo_code import GATEWAY_MINIMUM, PromoCode
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.payments.models import Payment


class BookingPromo:

    @staticmethod
    def quote(booking_id: int, customer_id: int, promo_code: str) -> dict:
        """What this customer would pay for this booking with the code, or a ValueError saying why the code cannot be
        used. The discount is the code's percent of the booking's whole total (service, add-ons and travel), rounded
        half-up to 2 places, exactly as for the artist registration fee."""
        booking = Booking.objects.select_related('status').filter(booking_id=booking_id, customer_id=customer_id).first()
        if booking is None:
            raise ValueError(Constants.booking_not_found)
        promo = PromoCode.find_usable(promo_code, 'customer', customer_id=customer_id, except_booking_id=booking_id)
        if booking.status.name not in Booking.ACTIVE_STATUSES:
            raise ValueError(Constants.promo_not_applicable_booking)
        # The first version covers a booking paid in one go: the 20% advance plan, and a booking that already has money
        # or coins applied to it, are left out (a discount would change what is still due later).
        if booking.payment_option == 'advance':
            raise ValueError(Constants.promo_advance_booking)
        if Payment.total_settled_for_booking(booking_id) > 0:
            raise ValueError(Constants.promo_not_applicable_booking)
        total = booking.total_amount
        discount = PromoCode.discount_amount(total, promo.discount_percent)
        payable = total - discount
        # A discount that comes to nothing, or leaves less than the gateway can charge (but more than nothing), is refused.
        if discount <= 0 or 0 < payable < GATEWAY_MINIMUM:
            raise ValueError(Constants.promo_not_applicable_booking)
        return {
            'booking': booking, 'promo': promo, 'total': total, 'discount_percent': promo.discount_percent,
            'discount': discount, 'payable': payable,
        }

    @staticmethod
    def quote_group(entries: list, customer_id: int, promo_code: str) -> dict:
        """What this customer would pay for several bookings paid together with the code, or a ValueError saying why the code cannot
        be used. `entries` is [{'booking': row, 'amount': what is still due on it}], the server's own figures. The code's percent comes
        off each booking's own amount (the travel fee sits on one booking of a visit, so the group's discount is the percent of the
        group's total, travel counted once), rounded half-up; any rounding difference goes on the largest booking so the shares always
        add up to exactly the percent of the whole. Same rules as one booking: not an advance booking, nothing settled on it yet, and
        a code that covers everything is refused (it would need no gateway order)."""
        from decimal import Decimal
        promo = PromoCode.find_usable(promo_code, 'customer', customer_id=customer_id)
        if promo.discount_percent >= 100:
            raise ValueError(Constants.promo_group_covers_all)
        for entry in entries:
            booking_id = entry['booking']['booking_id']
            if Booking.objects.filter(booking_id=booking_id, payment_option='advance').exists():
                raise ValueError(Constants.promo_advance_booking)
            if Payment.total_settled_for_booking(booking_id) > 0:
                raise ValueError(Constants.promo_not_applicable_booking)
        amounts = [entry['amount'] for entry in entries]
        shares = [PromoCode.discount_amount(amount, promo.discount_percent) for amount in amounts]
        shares[amounts.index(max(amounts))] += PromoCode.discount_amount(sum(amounts), promo.discount_percent) - sum(shares)
        discount, payable = sum(shares, Decimal('0')), sum(amounts) - sum(shares)
        # A code that comes to nothing, that leaves any booking with nothing to pay, or leaves the whole less than the gateway can
        # charge, is refused. (A booking left at nothing could only happen with a code of 99.99% on a tiny amount.)
        if discount <= 0 or any(amount - share <= 0 for amount, share in zip(amounts, shares)) or payable < GATEWAY_MINIMUM:
            raise ValueError(Constants.promo_not_applicable_booking)
        return {'promo': promo, 'shares': shares, 'discount': discount, 'payable': payable, 'total': sum(amounts)}
