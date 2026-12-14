import random
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import models, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

# booking_date/start_time/end_time are entered and displayed as IST wall-clock
# values (confirmed 2026-09-09) — the server's own TIME_ZONE is UTC, so combining
# them with Django's default active timezone (via timezone.make_aware) would
# silently mis-locate every appointment by IST's +5:30 offset. Booking.to_aware()
# is the one place that turns a (date, time) pair into a real moment in time;
# every expiry/grace-window/"now" comparison in this app must go through it
# instead of datetime.combine()+timezone.make_aware() directly.
IST = ZoneInfo('Asia/Kolkata')


class Booking(models.Model):
    CANCELLED_BY_CHOICES = [('customer', 'Customer'), ('artist', 'Artist')]
    # How the customer chose to pay: all at once, or a 20% advance online (Configurations.advance_payment_percent)
    # with the rest handed to the artist at the end of the service.
    PAYMENT_OPTION_CHOICES = [('full', 'Full payment'), ('advance', 'Advance payment')]
    # The artist's answer about the rest of an advance booking: received, or not received. Null until they answer
    # (and always null on a full-payment booking).
    BALANCE_STATUS_CHOICES = [('received', 'Received'), ('not_received', 'Not received')]

    ACTIVE_STATUSES = ['pending', 'confirmed', 'in_progress']

    @staticmethod
    def blocking_filter() -> Q:
        """Which bookings hold the artist's calendar. A booking blocks its slot only once the customer
        has actually paid (or the artist has confirmed it). A 'pending' booking nobody has paid for is
        just a reservation attempt: a customer who opens the payment page and leaves must not lock the
        slot against everyone else. If two customers race for one slot, the first payment wins and the
        other is refunded (see PaymentSettlementService)."""
        from sunndari_apps.payments.models import Payment
        paid = Exists(Payment.objects.filter(
            booking_id=OuterRef('booking_id'), status__name__in=['paid', 'partially_refunded'],
        ))
        return Q(status__name__in=['confirmed', 'in_progress']) | (Q(status__name='pending') & paid)

    # 'in_progress' is deliberately absent from 'confirmed', and 'completed' from
    # 'in_progress' — those moves are only reachable through the Start Service PIN and
    # Completion PIN verification endpoints now.
    ARTIST_TRANSITIONS = {
        'pending': ['confirmed', 'cancelled'],
        'confirmed': ['cancelled'],
        'in_progress': ['no_show'],
    }

    booking_id = models.AutoField(primary_key=True)
    customer = models.ForeignKey(
        'authentication.User',
        on_delete=models.CASCADE,
        related_name='bookings_as_customer',
    )
    artist = models.ForeignKey(
        'artists.ArtistProfile',
        on_delete=models.CASCADE,
        related_name='bookings',
    )
    sub_category = models.ForeignKey(
        'core.ServiceSubCategory',
        on_delete=models.PROTECT,
        related_name='bookings',
    )
    package = models.ForeignKey(
        'artists.PricingPackage',
        on_delete=models.PROTECT,
        related_name='bookings',
    )
    location_type = models.ForeignKey(
        'core.LocationType',
        on_delete=models.PROTECT,
        related_name='bookings',
    )
    address = models.ForeignKey(
        'users.CustomerAddress',
        on_delete=models.PROTECT,
        related_name='bookings',
        null=True,
        blank=True,
    )
    # In-Salon bookings only: the artist's salon the customer chose. The address is kept (switched off, never erased)
    # even if the artist later deletes it, and salon_address_snapshot is what it said at booking time, so editing or
    # deleting the address never rewrites a booking. Null for Home Visit / On-Site Event and for older bookings.
    salon_address = models.ForeignKey(
        'artists.ArtistSalonAddress',
        # RESTRICT: a used address cannot be erased on its own (the artist "deletes" it by switching it off), but it
        # still goes along with the artist when the artist and their bookings are removed together.
        on_delete=models.RESTRICT,
        related_name='bookings',
        null=True,
        blank=True,
    )
    salon_address_snapshot = models.JSONField(null=True, blank=True)
    booking_date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    status = models.ForeignKey(
        'core.BookingStatus',
        on_delete=models.PROTECT,
        related_name='bookings',
    )
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    # total_amount = package price + selected add-ons + travel_fee, all computed server-side
    # at creation. The fields below are snapshots taken at that moment (null on bookings that
    # pre-date them) so later changes to the artist's rates/settings never rewrite history.
    travel_fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    # One visit = one trip for the artist, however many services (bookings) it holds. Every booking gets a random reference when it is
    # made; an app booking more services for the same visit sends that reference back, and the travel fee is then charged only once
    # across the visit's active bookings (see customers/visit_travel_fee.py). Null on bookings that pre-date it, which stand alone.
    visit_group = models.CharField(max_length=40, null=True, blank=True, db_index=True)
    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    platform_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    net_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    travel_minutes_before = models.PositiveIntegerField(null=True, blank=True)
    return_buffer_minutes = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(null=True, blank=True)
    cancelled_by = models.CharField(max_length=10, choices=CANCELLED_BY_CHOICES, null=True, blank=True)
    cancellation_reason = models.CharField(max_length=300, null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    # Advance payment. payment_option 'full' (the default, and what every booking made before this existed has)
    # behaves exactly as before. For 'advance', advance_amount is the online part, fixed when the booking is made so a
    # later change to the percentage never alters what was quoted. What is still owed is never stored: it is
    # total_amount minus what has been settled. balance_status is the artist's answer about that rest, and who gave it
    # and when is kept with it.
    payment_option = models.CharField(max_length=10, choices=PAYMENT_OPTION_CHOICES, default='full')
    advance_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    balance_status = models.CharField(max_length=12, choices=BALANCE_STATUS_CHOICES, null=True, blank=True)
    balance_confirmed_at = models.DateTimeField(null=True, blank=True)
    balance_confirmed_by = models.ForeignKey(
        'authentication.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )

    # Booking OTP — generated right after booking creation, delivered to the artist.
    # Verified by the artist as part of the "I've Arrived" action (proves the artist
    # holds the correct booking-issued credential before arrival is accepted).
    booking_otp = models.IntegerField(null=True, blank=True)
    booking_otp_expiry = models.DateTimeField(null=True, blank=True)
    booking_otp_attempts = models.IntegerField(default=0)
    booking_otp_locked_until = models.DateTimeField(null=True, blank=True)
    booking_otp_verified_at = models.DateTimeField(null=True, blank=True)

    # On-my-way / arrival sub-stage timestamps. Status stays 'confirmed' across these —
    # the sub-stage is derived from which of these timestamps is set.
    on_my_way_at = models.DateTimeField(null=True, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)

    # Start Service PIN — generated on arrival, shown to the customer, entered by the
    # artist to transition the booking into 'in_progress'.
    start_service_pin = models.IntegerField(null=True, blank=True)
    start_pin_expiry = models.DateTimeField(null=True, blank=True)
    start_pin_attempts = models.IntegerField(default=0)
    start_pin_locked_until = models.DateTimeField(null=True, blank=True)
    service_started_at = models.DateTimeField(null=True, blank=True)

    # Completion PIN — generated once service starts, shown to the customer, entered
    # by the artist to transition the booking into 'completed'.
    completion_pin = models.IntegerField(null=True, blank=True)
    completion_pin_expiry = models.DateTimeField(null=True, blank=True)
    completion_pin_attempts = models.IntegerField(default=0)
    completion_pin_locked_until = models.DateTimeField(null=True, blank=True)
    service_completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'bookings'
        indexes = [
            models.Index(fields=['customer']),
            models.Index(fields=['artist']),
            models.Index(fields=['booking_date']),
        ]

    def __str__(self):
        return f"Booking #{self.booking_id} (Customer #{self.customer_id} → Artist #{self.artist_id})"

    VALUES_FIELDS = (
        'booking_id', 'customer_id', 'artist_id', 'sub_category_id', 'package_id',
        'location_type_id', 'address_id', 'booking_date', 'start_time', 'end_time',
        'status_id', 'total_amount', 'notes', 'cancelled_by', 'cancellation_reason',
        'expires_at', 'created_at', 'updated_at',
        # Lifecycle sub-stage timestamps — safe to expose publicly (unlike the OTP/PIN
        # fields on LIFECYCLE_FIELDS): they carry no verification value, and the frontend
        # needs them to tell 'upcoming' / 'on the way' / 'arrived' apart while status
        # stays 'confirmed' across all three.
        'on_my_way_at', 'arrived_at', 'service_started_at', 'service_completed_at',
    )

    # Backend-internal only — deliberately excluded from VALUES_FIELDS/CustomersUtils.MAPS
    # so the lifecycle-credential fields (OTP/PINs) never flow through the public
    # get/get_all booking endpoints, no matter what `values`/columns filter is requested.
    LIFECYCLE_FIELDS = (
        'booking_id', 'customer_id', 'artist_id', 'status_id', 'booking_date',
        'start_time', 'end_time', 'location_type_id',
        'booking_otp', 'booking_otp_expiry', 'booking_otp_attempts',
        'booking_otp_locked_until', 'booking_otp_verified_at',
        'on_my_way_at', 'arrived_at',
        'start_service_pin', 'start_pin_expiry', 'start_pin_attempts',
        'start_pin_locked_until', 'service_started_at',
        'completion_pin', 'completion_pin_expiry', 'completion_pin_attempts',
        'completion_pin_locked_until', 'service_completed_at',
    )

    def create(
        self,
        customer_id: int,
        artist_id: int,
        sub_category_id: int,
        package_id: int,
        location_type_id: int,
        booking_date,
        start_time,
        end_time,
        status_id: int,
        total_amount,
        address_id: int = None,
        notes: str = None,
        salon_address=None,
        lock_minutes: int = 15,
        travel_fee=0,
        commission_rate=None,
        platform_fee=None,
        net_amount=None,
        travel_minutes_before: int = None,
        return_buffer_minutes: int = None,
        payment_option: str = 'full',
        advance_amount=None,
        visit_group: str = None,
    ) -> int:
        self.customer_id = customer_id
        self.artist_id = artist_id
        self.sub_category_id = sub_category_id
        self.package_id = package_id
        self.location_type_id = location_type_id
        self.address_id = address_id
        if salon_address is not None:
            self.salon_address_id = salon_address.salon_address_id
            self.salon_address_snapshot = salon_address.booking_snapshot()
        self.booking_date = booking_date
        self.start_time = start_time
        self.end_time = end_time
        self.status_id = status_id
        self.total_amount = total_amount
        self.notes = notes
        self.travel_fee = travel_fee
        self.commission_rate = commission_rate
        self.platform_fee = platform_fee
        self.net_amount = net_amount
        self.travel_minutes_before = travel_minutes_before
        self.return_buffer_minutes = return_buffer_minutes
        self.payment_option = payment_option
        self.advance_amount = advance_amount
        self.visit_group = visit_group
        self.expires_at = timezone.now() + timedelta(minutes=lock_minutes)
        self.save()
        return self.booking_id

    @staticmethod
    def to_aware(date_obj, time_obj):
        """Combine a booking's date/time into a real, comparable moment — interpreted
        as IST wall-clock time, not the server's default UTC. Use this (never
        datetime.combine()+timezone.make_aware()) anywhere a booking's schedule needs
        to be compared against timezone.now()."""
        return datetime.combine(date_obj, time_obj).replace(tzinfo=IST)

    @staticmethod
    def is_past_missed_deadline(booking_date, start_time, grace_hours: int = None) -> bool:
        """A booking nobody has acted on within bookingDate+startTime+grace is treated
        as missed — this is the single source of truth for that deadline, used by both
        the sweeping cron and the API-level guard on forward-progressing actions
        (accept/on-my-way/arrived/start), so a booking can never be advanced through an
        expired window purely because the cron hasn't run yet."""
        from sunndari.config import Configurations
        grace = grace_hours if grace_hours is not None else Configurations.booking_missed_grace_hours
        deadline = Booking.to_aware(booking_date, start_time) + timedelta(hours=grace)
        return timezone.now() > deadline

    @staticmethod
    def with_display_expiry(rows: list) -> list:
        """The public 'expiresAt' field means two different things depending on status,
        by design (mutates the raw dicts before they reach CustomersUtils.mapper() —
        the existing 'expires_at' -> 'expiresAt' rename picks up whichever value ends
        up here, no new field needed):
          - pending: the existing 15-minute payment-lock deadline (unchanged behaviour).
          - confirmed / in_progress: overloaded to the missed-status grace deadline
            (bookingDate+startTime+grace) — the deadline that actually matters once a
            booking is past the payment-lock stage.
          - anything else (completed/cancelled/no_show): null — the field stops being
            meaningful once a booking is in a terminal state.
        """
        from sunndari.config import Configurations
        from sunndari_apps.core.models.booking_status import BookingStatus

        if not rows:
            return rows
        status_ids = {row['status_id'] for row in rows}
        status_names = dict(
            BookingStatus.objects.filter(status_id__in=status_ids).values_list('status_id', 'name')
        )
        for row in rows:
            status_name = status_names.get(row['status_id'])
            if status_name in ('confirmed', 'in_progress'):
                row['expires_at'] = Booking.to_aware(row['booking_date'], row['start_time']) + timedelta(
                    hours=Configurations.booking_missed_grace_hours,
                )
            elif status_name != 'pending':
                row['expires_at'] = None
        return rows

    @staticmethod
    def get(booking_id: int) -> dict:
        return Booking.objects.filter(booking_id=booking_id).values(*Booking.VALUES_FIELDS).first()

    @staticmethod
    def get_lifecycle_state(booking_id: int) -> dict:
        return Booking.objects.filter(booking_id=booking_id).values(*Booking.LIFECYCLE_FIELDS).first()

    @staticmethod
    def get_all(
        customer_id: int = None,
        artist_id: int = None,
        sort_by: str = '',
        sort_order: str = 'asc',
        filter_key: str = '',
        filter_value: str = '',
        search_key: str = '',
        payment_status: str = '',
    ) -> list:
        data = Booking.objects.all()
        if customer_id:
            data = data.filter(customer_id=customer_id)
        if artist_id:
            data = data.filter(artist_id=artist_id).filter(Booking.artist_visible_filter())
        if payment_status:
            data = Booking.filter_by_payment(data, payment_status)
        if filter_key and filter_value:
            lookup = '__exact' if filter_value.isdigit() else '__icontains'
            data = data.filter(**{f'{filter_key}{lookup}': filter_value})
        if search_key:
            data = data.filter(Q(notes__icontains=search_key))
        if sort_by:
            data = data.order_by(('-' if sort_order == 'desc' else '') + sort_by)
        else:
            data = data.order_by('-created_at')
        return list(data.values(*Booking.VALUES_FIELDS))

    # filter_key values that select by payment: filter_value is 'paid' or 'unpaid'.
    PAYMENT_FILTER_KEYS = ('paymentStatus', 'payment_status')

    @staticmethod
    def filter_by_payment(queryset, value: str):
        """'paid' = money is held for the booking (a 'paid' or 'partially_refunded' payment).
        'unpaid' = it never received a successful payment (still awaiting payment, or the payment
        failed). A booking that was paid and then fully refunded is in neither list."""
        from sunndari_apps.payments.models import Payment
        value = (value or '').lower()
        if value not in ('paid', 'unpaid'):
            raise ValueError("filter_value for paymentStatus must be 'paid' or 'unpaid'")
        def has(*names):
            return Exists(Payment.objects.filter(booking_id=OuterRef('booking_id'), status__name__in=names))
        if value == 'paid':
            return queryset.filter(has('paid', 'partially_refunded'))
        return queryset.exclude(has('paid', 'partially_refunded', 'refunded'))

    @staticmethod
    def has_overlap(artist_id: int, booking_date, start_time, end_time, exclude_booking_id: int = None) -> bool:
        qs = Booking.objects.filter(
            artist_id=artist_id,
            booking_date=booking_date,
            start_time__lt=end_time,
            end_time__gt=start_time,
        ).filter(Booking.blocking_filter())
        if exclude_booking_id:
            qs = qs.exclude(booking_id=exclude_booking_id)
        return qs.exists()

    @staticmethod
    def artist_visible_filter() -> Q:
        """Which bookings an artist may see. A booking the customer has not paid for is only a reservation
        attempt, so it stays invisible to the artist while it is pending, and also if it is cancelled or
        expires without ever being paid. Once any payment has succeeded (even if later refunded) the
        artist can see it as before."""
        from sunndari_apps.payments.models import Payment
        ever_paid = Exists(Payment.objects.filter(
            booking_id=OuterRef('booking_id'), status__name__in=['paid', 'partially_refunded', 'refunded'],
        ))
        return ever_paid | ~Q(status__name__in=['pending', 'cancelled'])

    @staticmethod
    def slot_taken_by_other(booking_id: int) -> bool:
        """True when a paid/confirmed booking now occupies this (still unpaid) booking's slot."""
        from sunndari_apps.customers.slot_rules import booking_conflicts
        booking = Booking.objects.filter(booking_id=booking_id).first()
        return bool(booking) and booking_conflicts(booking)

    @staticmethod
    def get_booked_ranges(artist_id: int, booking_date) -> list:
        return list(
            Booking.objects.filter(
                artist_id=artist_id,
                booking_date=booking_date,
            ).filter(Booking.blocking_filter()).values('start_time', 'end_time')
        )

    @staticmethod
    def get_blocked_ranges(artist_id: int, booking_date) -> list:
        """The stretches the artist is out for on this day, clamped to it: each appointment widened by the travel and
        return it needs, with consecutive Home Visits joined into one chain (travel only before the first, return only
        after the last). The windows other appointments must stay clear of."""
        from sunndari_apps.customers.slot_rules import ArtistDay
        day = ArtistDay(artist_id, booking_date)
        day.load_bookings()
        return [
            {'start_time': time(begin // 60, begin % 60), 'end_time': time(end // 60, end % 60)}
            for begin, end in day.blocked_ranges()
        ]

    @staticmethod
    def generate_booking_otp(booking_id: int, booking_date, end_time, buffer_hours: int = 2) -> int:
        """Generated once, right after booking creation. Stays valid through the whole
        upcoming/on-my-way window and is verified by the artist as part of "I've Arrived" —
        so its expiry is tied to the appointment's own scheduled end (+ a running-late
        buffer), not a short fixed window like the login OTP."""
        otp = random.randint(100000, 999999)
        expiry = Booking.to_aware(booking_date, end_time) + timedelta(hours=buffer_hours)
        booking = Booking.objects.get(booking_id=booking_id)
        booking.booking_otp = otp
        booking.booking_otp_expiry = expiry
        booking.booking_otp_attempts = 0
        booking.booking_otp_locked_until = None
        booking.booking_otp_verified_at = None
        booking.save()
        return otp

    @staticmethod
    def is_booking_otp_locked(booking_id: int) -> bool:
        """Mirrors User.is_locked_out(): same 5-attempt / 30-minute lockout convention,
        auto-clearing the lock once it has expired."""
        booking = Booking.objects.get(booking_id=booking_id)
        if booking.booking_otp_locked_until and timezone.now() < booking.booking_otp_locked_until:
            return True
        if booking.booking_otp_locked_until and timezone.now() >= booking.booking_otp_locked_until:
            booking.booking_otp_locked_until = None
            booking.booking_otp_attempts = 0
            booking.save()
        return False

    @staticmethod
    def record_booking_otp_failure(booking_id: int, max_attempts: int = 5, lockout_minutes: int = 30) -> None:
        booking = Booking.objects.get(booking_id=booking_id)
        booking.booking_otp_attempts += 1
        if booking.booking_otp_attempts >= max_attempts:
            booking.booking_otp_locked_until = timezone.now() + timedelta(minutes=lockout_minutes)
        booking.save()

    @staticmethod
    def confirm_arrival(booking_id: int, booking_date, end_time, buffer_hours: int = 2) -> int:
        """Called only after the Booking OTP has already been validated by the caller.
        Consumes the Booking OTP (single-use — cleared here, not just flagged) and mints
        the Start Service PIN in the same write. PIN expiry mirrors the Booking OTP's own
        policy: valid through the rest of the scheduled slot plus a running-late buffer."""
        pin = random.randint(1000, 9999)
        expiry = Booking.to_aware(booking_date, end_time) + timedelta(hours=buffer_hours)
        booking = Booking.objects.get(booking_id=booking_id)
        booking.arrived_at = timezone.now()
        booking.booking_otp = None
        booking.booking_otp_expiry = None
        booking.booking_otp_attempts = 0
        booking.booking_otp_locked_until = None
        booking.booking_otp_verified_at = timezone.now()
        booking.start_service_pin = pin
        booking.start_pin_expiry = expiry
        booking.start_pin_attempts = 0
        booking.start_pin_locked_until = None
        booking.save()
        return pin

    @staticmethod
    def is_start_pin_locked(booking_id: int) -> bool:
        booking = Booking.objects.get(booking_id=booking_id)
        if booking.start_pin_locked_until and timezone.now() < booking.start_pin_locked_until:
            return True
        if booking.start_pin_locked_until and timezone.now() >= booking.start_pin_locked_until:
            booking.start_pin_locked_until = None
            booking.start_pin_attempts = 0
            booking.save()
        return False

    @staticmethod
    def record_start_pin_failure(booking_id: int, max_attempts: int = 5, lockout_minutes: int = 30) -> None:
        booking = Booking.objects.get(booking_id=booking_id)
        booking.start_pin_attempts += 1
        if booking.start_pin_attempts >= max_attempts:
            booking.start_pin_locked_until = timezone.now() + timedelta(minutes=lockout_minutes)
        booking.save()

    @staticmethod
    def start_service(booking_id: int, in_progress_status_id: int, booking_date, end_time, buffer_hours: int = 2) -> None:
        """Called only after the Start Service PIN has already been validated by the
        caller. Consumes the Start PIN (single-use). The Completion PIN is NOT minted here
        any more: the artist asks for it when the service is finished (issue_completion_pin),
        and only then is it sent to the customer."""
        booking = Booking.objects.get(booking_id=booking_id)
        booking.status_id = in_progress_status_id
        booking.service_started_at = timezone.now()
        booking.start_service_pin = None
        booking.start_pin_expiry = None
        booking.start_pin_attempts = 0
        booking.start_pin_locked_until = None
        booking.save()

    @staticmethod
    def issue_start_pin(booking_id: int, booking_date, end_time, buffer_hours: int = 2) -> bool:
        """Mints the Start Service PIN for an In-Salon booking, whose artist never 'arrives' (see confirm_arrival for
        the Home Visit path). Returns True if a new PIN was minted, False if a still-valid one already exists (kept as
        it is, so a repeated request can never refresh the attempt counter). Valid through the scheduled end plus the
        running-late buffer, the same policy as the arrival PIN. Records no arrival: arrived_at stays empty."""
        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(booking_id=booking_id)
            now = timezone.now()
            if booking.start_service_pin is not None and booking.start_pin_expiry and now <= booking.start_pin_expiry:
                return False
            booking.start_service_pin = random.randint(1000, 9999)
            booking.start_pin_expiry = max(
                Booking.to_aware(booking_date, end_time) + timedelta(hours=buffer_hours),
                now + timedelta(hours=buffer_hours),
            )
            booking.start_pin_attempts = 0
            booking.start_pin_locked_until = None
            booking.save()
            return True

    @staticmethod
    def issue_completion_pin(booking_id: int, booking_date, end_time, buffer_hours: int = 2) -> bool:
        """Mints the Completion PIN when the artist asks to complete the service. Returns True
        if a new PIN was minted, False if a still-valid one already exists (kept as it is, so a
        repeated request can never refresh the attempt counter). The PIN stays valid through the
        scheduled end plus the running-late buffer, but never for less than that buffer from now
        (the service may have overrun its slot)."""
        with transaction.atomic():
            booking = Booking.objects.select_for_update().get(booking_id=booking_id)
            now = timezone.now()
            if booking.completion_pin is not None and booking.completion_pin_expiry and now <= booking.completion_pin_expiry:
                return False
            booking.completion_pin = random.randint(1000, 9999)
            booking.completion_pin_expiry = max(
                Booking.to_aware(booking_date, end_time) + timedelta(hours=buffer_hours),
                now + timedelta(hours=buffer_hours),
            )
            booking.completion_pin_attempts = 0
            booking.completion_pin_locked_until = None
            booking.save()
            return True

    @staticmethod
    def is_completion_pin_locked(booking_id: int) -> bool:
        booking = Booking.objects.get(booking_id=booking_id)
        if booking.completion_pin_locked_until and timezone.now() < booking.completion_pin_locked_until:
            return True
        if booking.completion_pin_locked_until and timezone.now() >= booking.completion_pin_locked_until:
            booking.completion_pin_locked_until = None
            booking.completion_pin_attempts = 0
            booking.save()
        return False

    @staticmethod
    def record_completion_pin_failure(booking_id: int, max_attempts: int = 5, lockout_minutes: int = 30) -> None:
        booking = Booking.objects.get(booking_id=booking_id)
        booking.completion_pin_attempts += 1
        if booking.completion_pin_attempts >= max_attempts:
            booking.completion_pin_locked_until = timezone.now() + timedelta(minutes=lockout_minutes)
        booking.save()

    @staticmethod
    def complete_service(booking_id: int, completed_status_id: int) -> None:
        """Called only after the Completion PIN has already been validated by the caller.
        Consumes the Completion PIN (single-use) in the same write as the status transition."""
        booking = Booking.objects.get(booking_id=booking_id)
        booking.status_id = completed_status_id
        booking.service_completed_at = timezone.now()
        booking.completion_pin = None
        booking.completion_pin_expiry = None
        booking.completion_pin_attempts = 0
        booking.completion_pin_locked_until = None
        booking.save()

    @staticmethod
    def update_status(
        booking_id: int,
        status_id: int,
        cancelled_by: str = None,
        cancellation_reason: str = None,
    ) -> None:
        booking = Booking.objects.get(booking_id=booking_id)
        booking.status_id = status_id
        if cancelled_by is not None:
            booking.cancelled_by = cancelled_by
        if cancellation_reason is not None:
            booking.cancellation_reason = cancellation_reason
        if cancelled_by is not None:
            # Booking is being rejected (pending) or cancelled (confirmed) — void every
            # verification credential issued for it so none can be replayed against a
            # dead booking, even though state checks elsewhere would already block it.
            booking.booking_otp = None
            booking.booking_otp_expiry = None
            booking.start_service_pin = None
            booking.start_pin_expiry = None
            booking.completion_pin = None
            booking.completion_pin_expiry = None
            # A dead booking can't be rescheduled — close any open request on it.
            from sunndari_apps.customers.models.reschedule import BookingReschedule
            BookingReschedule.cancel_pending_for_booking(booking_id)
        booking.save()

    @staticmethod
    def mark_missed(booking_id: int, no_show_status_id: int) -> int:
        """Auto-expiry sweep target: a pending/confirmed booking whose scheduled window
        elapsed with nobody acting on it. Reuses the existing 'no_show' status rather
        than a new one — voids every outstanding credential, same as a cancellation,
        since none of them can legitimately be used against a dead booking anymore."""
        from sunndari_apps.customers.models.reschedule import BookingReschedule
        BookingReschedule.cancel_pending_for_booking(booking_id)
        return Booking.objects.filter(booking_id=booking_id).update(
            status_id=no_show_status_id,
            booking_otp=None,
            booking_otp_expiry=None,
            start_service_pin=None,
            start_pin_expiry=None,
            completion_pin=None,
            completion_pin_expiry=None,
            updated_at=timezone.now(),
        )

    @staticmethod
    def reschedule_slot(booking_id: int, booking_date, start_time, end_time, buffer_hours: int = 2) -> None:
        """Moves a booking to a new slot. The Booking OTP already delivered to the artist is
        kept, but its expiry follows the new appointment (it was computed from the old end
        time, so left alone it would expire before — or long after — the new slot)."""
        booking = Booking.objects.get(booking_id=booking_id)
        booking.booking_date = booking_date
        booking.start_time = start_time
        booking.end_time = end_time
        if booking.booking_otp is not None:
            booking.booking_otp_expiry = Booking.to_aware(booking_date, end_time) + timedelta(hours=buffer_hours)
        booking.save()

    @staticmethod
    def mark_on_my_way(booking_id: int) -> None:
        Booking.objects.filter(booking_id=booking_id).update(
            on_my_way_at=timezone.now(), updated_at=timezone.now(),
        )
