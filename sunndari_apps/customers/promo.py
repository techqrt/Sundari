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
