from decimal import Decimal

from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.models.booking_addon import BookingAddOn
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.users.models.customer_address import CustomerAddress
from sunndari_apps.payments.models import Payment
from sunndari_apps.artists.models.promo_code import PromoRedemption
from sunndari_apps.customers.models.completion_proof import BookingCompletionProof


class BookingExtras:
    """Adds the fields that live outside Booking.VALUES_FIELDS to mapped booking rows.

    The customer and the artist see the same booking, but not the same numbers: the artist
    additionally gets the platform fee / net amount / travel buffers. Those are the artist's
    own earnings figures and are never returned to the customer."""

    CUSTOMER_COLUMNS = {'travelFee': 'travel_fee', 'visitGroup': 'visit_group'}
    ARTIST_COLUMNS = {
        'travelFee': 'travel_fee',
        'visitGroup': 'visit_group',
        'platformFee': 'platform_fee',
        'netAmount': 'net_amount',
        'travelMinutesBefore': 'travel_minutes_before',
        'returnBufferMinutes': 'return_buffer_minutes',
    }
    # Customer only: the price before a promo code, what the code takes off and which code. totalAmount is then what the
    # customer pays; the stored total, which the artist sees and earnings are worked out from, is never changed.
    PROMO_COLUMNS = ('originalAmount', 'discountAmount', 'promoCode')
    ADDONS_COLUMN = 'addOns'
    ADDRESS_COLUMN = 'address'          # the booking's full address, shown to its customer and its artist
    SALON_COLUMN = 'salonAddress'       # In-Salon bookings: the salon as it was when booked (null for other types)
    PAYMENT_COLUMN = 'paymentStatus'    # paid / unpaid / refunded, worked out from the booking's payments
    LABEL_COLUMN = 'statusLabel'        # the text to show for the booking's status (see status_label)
    COMPLETED_AND_PAID = 'Completed and Payment Received'
    SUMMARY_COLUMN = 'paymentSummary'    # the total, what is paid, what is still owed and the artist's answer about it
    PROOF_COLUMN = 'completionProof'    # the artist's photo of the finished service: {uploadedAt, url}, or null until it exists

    @classmethod
    def extra_names(cls, for_artist: bool) -> set:
        promo = set() if for_artist else set(cls.PROMO_COLUMNS)
        return promo | set((cls.ARTIST_COLUMNS if for_artist else cls.CUSTOMER_COLUMNS)) | {cls.ADDONS_COLUMN, cls.ADDRESS_COLUMN, cls.SALON_COLUMN, cls.PAYMENT_COLUMN, cls.LABEL_COLUMN, cls.PROOF_COLUMN, cls.SUMMARY_COLUMN}

    @classmethod
    def split_columns(cls, columns: list, for_artist: bool):
        """(columns for the pandas mapper, extra columns) — mapper keeps raising on unknown names."""
        extras = cls.extra_names(for_artist)
        mapper_columns = [column for column in columns if column not in extras]
        extra_columns = [column for column in columns if column in extras]
        if columns and not mapper_columns:
            mapper_columns = ['bookingId']
        return mapper_columns, extra_columns

    @staticmethod
    def _money(value):
        return None if value is None else f'{value:.2f}'

    @staticmethod
    def payment_status(payment_names) -> str:
        """'paid' when money is held for the booking (a 'paid' or 'partially_refunded' payment, the same meaning as the
        paymentStatus list filter), 'refunded' when it was paid and then fully refunded, otherwise 'unpaid' (never paid,
        or the attempt failed)."""
        names = set(payment_names)
        if names & {'paid', 'partially_refunded'}:
            return 'paid'
        return 'refunded' if 'refunded' in names else 'unpaid'

    @classmethod
    def payment_summary(cls, row: dict, paid_so_far) -> dict:
        """What the app shows about the money: the total, the plan, what has been paid, what is still owed (never stored:
        total minus what is settled) and the artist's answer about the rest."""
        total = row['total_amount']
        advance = row.get('advance_amount') if row.get('payment_option') == 'advance' else None
        due = max(total - paid_so_far, Decimal('0'))
        balance_status = row.get('balance_status')
        if advance is not None and due == 0:
            # Nothing is owed any more (the artist declared it received, or the customer paid it online after a No): the
            # balance reads as received. The artist's own answers are kept in the booking's declaration log.
            balance_status = 'received'
        return {
            'totalAmount': cls._money(total),
            'paymentOption': row.get('payment_option') or 'full',
            'advanceAmount': cls._money(advance),
            'paidAmount': cls._money(paid_so_far),
            'balanceDue': cls._money(due),
            'balanceStatus': balance_status,
        }

    @classmethod
    def status_label(cls, status_name: str, payment_status: str) -> str:
        """The text for a booking's status. Only a completed booking whose payment was actually received reads
        'Completed and Payment Received'; a completed booking that was refunded (or never paid) just reads 'Completed',
        so the label never claims money that is not there. Every other status reads as its plain name."""
        if status_name == 'completed' and payment_status == 'paid':
            return cls.COMPLETED_AND_PAID
        return (status_name or '').replace('_', ' ').title()

    @staticmethod
    def salon_from_snapshot(snapshot):
        """A salon in the shape customers and artists receive: used for the copy saved on a booking (so a later edit
        or delete of the address never changes the booking) and for the artist page's list of choosable salons."""
        if not snapshot:
            return None
        return {
            'salonAddressId': snapshot['salon_address_id'], 'name': snapshot['name'],
            'addressLine1': snapshot['address_line_1'], 'addressLine2': snapshot['address_line_2'],
            'city': snapshot['city'], 'pinCode': snapshot['pin_code'],
            'latitude': snapshot['latitude'], 'longitude': snapshot['longitude'],
        }

    @classmethod
    def attach(cls, raw_rows: list, mapped_rows: list, for_artist: bool, only: list = None) -> list:
        if not raw_rows:
            return mapped_rows
        columns = cls.ARTIST_COLUMNS if for_artist else cls.CUSTOMER_COLUMNS
        wanted = set(only) if only else None
        booking_ids = [row['booking_id'] for row in raw_rows]
        stored = {
            row['booking_id']: row
            for row in Booking.objects.filter(booking_id__in=booking_ids).values(
                'booking_id', 'salon_address_snapshot', 'total_amount', 'payment_option', 'advance_amount', 'balance_status',
                *columns.values(),
            )
        }
        addons = BookingAddOn.get_for_bookings(booking_ids)
        status_names = dict(BookingStatus.objects.values_list('status_id', 'name'))
        proofs = dict(BookingCompletionProof.objects.filter(booking_id__in=booking_ids).values_list('booking_id', 'updated_at'))
        proof_route = '/artists/bookings/completion_proof/file/' if for_artist else '/customers/bookings/completion_proof/file/'
        settled = Payment.settled_totals(booking_ids)
        promos = {} if for_artist else PromoRedemption.shown_on_bookings(booking_ids)
        payment_names = {}
        for booking_id, name in Payment.objects.filter(booking_id__in=booking_ids).values_list('booking_id', 'status__name'):
            payment_names.setdefault(booking_id, set()).add(name)
        address_ids = {raw['address_id'] for raw in raw_rows if raw.get('address_id')}
        addresses = {
            row['address_id']: {
                'addressId': row['address_id'], 'addressLine1': row['address_line_1'],
                'addressLine2': row['address_line_2'], 'city': row['city'], 'pinCode': row['pin_code'],
            }
            for row in CustomerAddress.objects.filter(address_id__in=address_ids).values(
                'address_id', 'address_line_1', 'address_line_2', 'city', 'pin_code',
            )
        } if address_ids else {}
        for raw, data in zip(raw_rows, mapped_rows):
            row = stored.get(raw['booking_id'], {})
            for api_name, field in columns.items():
                if wanted is not None and api_name not in wanted:
                    continue
                value = row.get(field)
                data[api_name] = cls._money(value) if field in ('travel_fee', 'platform_fee', 'net_amount') else value
            if wanted is None or cls.ADDONS_COLUMN in wanted:
                data[cls.ADDONS_COLUMN] = [
                    {'addOnId': item['addon_id'], 'name': item['name'],
                     'price': cls._money(item['price']), 'durationMinutes': item['duration_minutes']}
                    for item in addons.get(raw['booking_id'], [])
                ]
            if wanted is None or cls.ADDRESS_COLUMN in wanted:
                data[cls.ADDRESS_COLUMN] = addresses.get(raw.get('address_id'))
            if wanted is None or cls.PROOF_COLUMN in wanted:
                uploaded_at = proofs.get(raw['booking_id'])
                data[cls.PROOF_COLUMN] = (
                    {'uploadedAt': uploaded_at, 'url': f"{proof_route}?booking_id={raw['booking_id']}"} if uploaded_at else None
                )
            payment_status = cls.payment_status(payment_names.get(raw['booking_id'], ()))
            paid_so_far = settled.get(raw['booking_id'], Decimal('0'))
            # An advance booking with only its advance paid is 'partially_paid', never 'paid': the label and the app must not
            # claim money that has not been received. A full-payment booking keeps the old meaning exactly.
            if row.get('payment_option') == 'advance' and payment_status == 'paid' and paid_so_far < row['total_amount']:
                payment_status = 'partially_paid'
            summary_row, summary_paid = row, paid_so_far
            if not for_artist:
                promo = promos.get(raw['booking_id'])
                # A discount still being paid for is meaningless once money has settled the booking some other way.
                if promo and not promo['settled'] and paid_so_far > 0:
                    promo = None
                discount = promo['discount'] if promo else Decimal('0')
                payable = row['total_amount'] - discount
                # What is shown as paid is money (and coins) only: the discount is already off the total.
                summary_row = {**row, 'total_amount': payable}
                summary_paid = paid_so_far - discount if promo and promo['settled'] else paid_so_far
                if 'totalAmount' in data:
                    data['totalAmount'] = cls._money(payable)
                shown = (cls._money(row['total_amount']), cls._money(discount), promo['code'] if promo else None)
                for name, value in zip(cls.PROMO_COLUMNS, shown):
                    if wanted is None or name in wanted:
                        data[name] = value
            if wanted is None or cls.SUMMARY_COLUMN in wanted:
                data[cls.SUMMARY_COLUMN] = cls.payment_summary(summary_row, summary_paid)
            if wanted is None or cls.PAYMENT_COLUMN in wanted:
                data[cls.PAYMENT_COLUMN] = payment_status
            if wanted is None or cls.LABEL_COLUMN in wanted:
                data[cls.LABEL_COLUMN] = cls.status_label(status_names.get(raw.get('status_id')), payment_status)
            if wanted is None or cls.SALON_COLUMN in wanted:
                data[cls.SALON_COLUMN] = cls.salon_from_snapshot(row.get('salon_address_snapshot'))
        return mapped_rows
