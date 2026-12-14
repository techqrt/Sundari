"""One visit, one travel fee. A customer who books several services from the same artist for the same day and place makes one booking per
service, but the artist travels once. The bookings of one visit share a `visit_group` reference; the travel fee sits on the first active
booking only, so the visit's total counts it exactly once whichever way the bookings are paid (alone or together).

When the booking carrying the fee is cancelled, the fee moves to the next still-unpaid booking of the visit (see hand_over), so the artist's
trip is not left uncharged. A cancelled booking is refunded in full by the payment rules, travel fee included, so the customer pays the trip
once overall: the old fee goes back and the new booking asks for it. A visit whose other bookings are all already PAID has nowhere to move
it, and the fee goes back with the refund: that case needs a rule on money already collected and is deliberately left alone."""
import uuid
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.payments.models import Payment

# A booking in these statuses still stands for the visit: the trip is (or may still be) made and its travel fee counts.
STANDING = ['pending', 'confirmed', 'in_progress', 'completed']


class VisitTravelFee:

    @staticmethod
    def resolve(customer_id: int, artist_id: int, booking_date, location_type_id: int, address_id, visit_group: str = None):
        """(reference for the new booking, whether a standing booking of this visit already carries the travel fee).
        No reference sent = a new visit. A reference that is not this customer's with this artist is refused with the same
        message whether it exists or not, so references cannot be probed. Must run inside a transaction: the visit's rows are locked, so
        two bookings made at the same moment cannot both decide they are first."""
        if not visit_group:
            return uuid.uuid4().hex, False
        rows = list(Booking.objects.select_for_update().select_related('status').filter(visit_group=visit_group))
        if not rows or any(row.customer_id != customer_id or row.artist_id != artist_id for row in rows):
            raise ValueError(Constants.visit_group_not_found)
        standing = [row for row in rows if row.status.name in STANDING]
        for row in standing:
            if (row.booking_date, row.location_type_id, row.address_id) != (booking_date, location_type_id, address_id):
                raise ValueError(Constants.visit_group_mismatch)
        return visit_group, any(row.travel_fee > 0 for row in standing)

    @staticmethod
    def hand_over(booking_id: int) -> bool:
        """Call after a booking was cancelled. If it carried the visit's travel fee, the fee goes to the next booking of the visit that is
        still unpaid (pending, full payment, nothing settled, no checkout open on it): its total, platform fee and net amount follow. Returns whether a fee was
        moved. Does nothing when the booking had no fee to hand over or when no sibling can take it (all paid, cancelled or advance)."""
        booking = Booking.objects.filter(booking_id=booking_id).first()
        if booking is None or not booking.visit_group or booking.travel_fee <= 0:
            return False
        with transaction.atomic():
            siblings = Booking.objects.select_for_update().filter(
                visit_group=booking.visit_group, status__name='pending', payment_option='full',
            ).exclude(booking_id=booking_id).order_by('booking_id')
            for sibling in siblings:
                if sibling.travel_fee > 0 or Payment.total_settled_for_booking(booking_id=sibling.booking_id) > 0:
                    continue
                # A checkout already open on the sibling was priced without the fee, and a paid payment settles the booking whatever
                # its amount: raising the total now would let the booking be paid in full for less than it costs.
                if Payment.objects.filter(booking_id=sibling.booking_id, status__name='pending').exists():
                    continue
                total = sibling.total_amount + booking.travel_fee
                platform_fee = round(total * sibling.commission_rate / 100, 2) if sibling.commission_rate is not None else sibling.platform_fee
                Booking.objects.filter(booking_id=sibling.booking_id).update(
                    travel_fee=booking.travel_fee, total_amount=total, platform_fee=platform_fee,
                    net_amount=None if platform_fee is None else total - platform_fee, updated_at=timezone.now(),
                )
                moved = True
                break
            else:
                moved = False
        if moved:
            from sunndari_apps.customers.firebase_utils import BookingFirebaseUtils
            BookingFirebaseUtils.sync_booking(booking_id=sibling.booking_id)
        return moved
