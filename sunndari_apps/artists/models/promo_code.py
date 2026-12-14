from decimal import ROUND_HALF_UP, Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from sunndari.constants import Constants

# The smallest amount Razorpay will create an order for (₹1). A discount that would leave less than this, but more than
# nothing, cannot be charged and is refused.
GATEWAY_MINIMUM = Decimal('1.00')


class PromoCode(models.Model):
    """A discount code, created and managed in the Django admin. An ARTIST code discounts the artist registration fee;
    a CUSTOMER code discounts a booking payment (`audience` says which, and a code of one audience is never valid for
    the other). discount_percent is the only discount input: the amounts are always calculated on the server, never
    taken from a client. Codes are stored upper-case and matched case-insensitively, across both audiences."""

    AUDIENCE_CHOICES = [('artist', 'Artist'), ('customer', 'Customer')]

    promo_id = models.AutoField(primary_key=True)
    code = models.CharField(max_length=40)
    audience = models.CharField(
        max_length=10, choices=AUDIENCE_CHOICES, default='artist', editable=False,
        help_text='Who may use the code. Set by the admin section the code is created in, never changed afterwards.',
    )
    # Customer codes only: whether the code is listed for customers in the app. A code that is not listed still works
    # when it is typed in. Artists never see a list, so it means nothing for an artist code.
    show_in_app = models.BooleanField(default=False, help_text='Customer codes only: list this code for customers in the app.')
    discount_percent = models.DecimalField(
        max_digits=5, decimal_places=2, validators=[MinValueValidator(1), MaxValueValidator(100)],
        help_text='Percentage taken off the registration fee (1 to 100). 100 makes registration free.',
    )
    is_active = models.BooleanField(default=True)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    max_redemptions = models.PositiveIntegerField(
        null=True, blank=True, help_text='Overall limit across all artists. Empty means unlimited.',
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'promo_codes'
        verbose_name = 'artist promo code'
        verbose_name_plural = 'artist promo codes'
        constraints = [
            models.UniqueConstraint(Lower('code'), name='unique_promo_code_case_insensitive'),
        ]

    def __str__(self):
        return f"{self.code} ({self.discount_percent}%)"

    def save(self, *args, **kwargs):
        self.code = (self.code or '').strip().upper()
        super().save(*args, **kwargs)

    @staticmethod
    def discount_amount(amount, percent) -> Decimal:
        """amount x percent / 100, rounded half-up to 2 places. The one place a discount is worked out, for the artist
        registration fee and for a customer's booking alike; only the server's own figures are ever passed in."""
        return (Decimal(amount) * Decimal(percent or 0) / Decimal(100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    @staticmethod
    def find_usable(
        code: str, audience: str, artist_id: int = None, customer_id: int = None, except_booking_id: int = None,
    ) -> 'PromoCode':
        """The promo code if this artist (audience 'artist') or customer (audience 'customer') may use it now; otherwise a
        ValueError saying why. Matched case-insensitively, and only among the codes of that audience. The checks are
        advisory here (nothing is recorded); the use itself is reserved under a lock when payment starts. For a customer,
        a use already held on `except_booking_id` itself is not counted: the customer coming back to the same booking
        (a failed or abandoned attempt) must be able to apply the code again."""
        promo = PromoCode.objects.filter(code=(code or '').strip().upper(), is_active=True, audience=audience).first()
        if promo is None:
            raise ValueError(Constants.promo_invalid)
        now = timezone.now()
        if (promo.valid_from and promo.valid_from > now) or (promo.valid_until and promo.valid_until < now):
            raise ValueError(Constants.promo_expired)
        live = PromoRedemption.objects.filter(promo=promo, status__in=['reserved', 'redeemed']).exclude(
            redemption_id__in=PromoRedemption.stale_reservations().values('redemption_id'))
        if except_booking_id is not None:
            live = live.exclude(payment__booking_id=except_booking_id)
        mine = live.filter(artist_id=artist_id) if audience == 'artist' else live.filter(customer_id=customer_id)
        if mine.exists():
            raise ValueError(Constants.promo_already_used)
        if promo.max_redemptions is not None and PromoRedemption.count_uses(live) >= promo.max_redemptions:
            raise ValueError(Constants.promo_fully_redeemed)
        return promo


class PromoRedemption(models.Model):
    """One use of a promo code on one payment: an artist's on a registration payment, or a customer's on a booking
    payment (exactly one of the two sides is filled, enforced below). 'reserved' while the payment is open,
    'redeemed' once it completes, 'released' if it fails or is abandoned (the code is usable again). An artist, and a
    customer, can hold only one live (reserved or redeemed) redemption per code."""

    STATUS_CHOICES = [('reserved', 'Reserved'), ('redeemed', 'Redeemed'), ('released', 'Released')]

    redemption_id = models.AutoField(primary_key=True)
    promo = models.ForeignKey(PromoCode, on_delete=models.PROTECT, related_name='redemptions')
    # The artist side (registration fee).
    artist = models.ForeignKey(
        'artists.ArtistProfile', on_delete=models.CASCADE, related_name='promo_redemptions', null=True, blank=True,
    )
    registration_payment = models.OneToOneField(
        'artists.ArtistRegistrationPayment', on_delete=models.CASCADE, related_name='redemption', null=True, blank=True,
    )
    # The customer side (booking payment). discount_amount is the rupees taken off, worked out on the server when the
    # payment is started; it counts toward the booking being settled, like the rupee value of redeemed coins.
    customer = models.ForeignKey(
        'authentication.User', on_delete=models.CASCADE, related_name='promo_redemptions', null=True, blank=True,
    )
    payment = models.OneToOneField(
        'payments.Payment', on_delete=models.CASCADE, related_name='promo_redemption', null=True, blank=True,
    )
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    # A code used on a multi-booking checkout (/payments/initiate_group/) has one row per booking payment, each holding that booking's own
    # share of the discount, and all pointing at the checkout's order: together they are ONE use of the code. Null for a use on a single
    # payment, which is every use before this existed.
    order = models.ForeignKey(
        'payments.PaymentOrder', on_delete=models.CASCADE, related_name='promo_redemptions', null=True, blank=True,
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='reserved')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'promo_redemptions'
        constraints = [
            models.UniqueConstraint(
                fields=['promo', 'artist'], condition=models.Q(status__in=['reserved', 'redeemed']),
                name='one_live_redemption_per_artist_per_promo',
            ),
            # The rows of one checkout share a use, so only a use on a single payment (no order) is held to one row here. A checkout's
            # single use is guarded by find_usable() under the code's write lock, which every payment start takes first.
            models.UniqueConstraint(
                fields=['promo', 'customer'], condition=models.Q(status__in=['reserved', 'redeemed'], order__isnull=True),
                name='one_live_redemption_per_customer_per_promo',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(artist__isnull=False, registration_payment__isnull=False, customer__isnull=True, payment__isnull=True)
                    | models.Q(artist__isnull=True, registration_payment__isnull=True, customer__isnull=False, payment__isnull=False)
                ),
                name='promo_redemption_is_an_artists_or_a_customers',
            ),
        ]

    def __str__(self):
        return f"Redemption #{self.redemption_id} ({self.status})"

    # ---- The customer life cycle: reserved when the payment starts, redeemed when it settles, released when it fails. ----

    @staticmethod
    def stale_cutoff():
        """A reservation on a payment still unpaid after this long no longer counts: the customer walked away."""
        from datetime import timedelta
        from sunndari.config import Configurations
        return timezone.now() - timedelta(minutes=Configurations.payment_pending_window_minutes)

    @staticmethod
    def stale_reservations():
        """Reserved customer uses whose payment is still pending past the pending window."""
        return PromoRedemption.objects.filter(
            status='reserved', customer__isnull=False,
            payment__status__name='pending', payment__created_at__lt=PromoRedemption.stale_cutoff(),
        )

    @staticmethod
    def release_stale_reservations(promo_id: int = None, customer_id: int = None) -> int:
        """Frees uses held by abandoned payments (idempotent). A capture that still arrives for such a payment is settled by
        the normal rules and takes its use back (see claim_for_payment)."""
        stale = PromoRedemption.stale_reservations()
        if promo_id is not None:
            stale = stale.filter(promo_id=promo_id)
        if customer_id is not None:
            stale = stale.filter(customer_id=customer_id)
        return PromoRedemption.objects.filter(
            redemption_id__in=list(stale.values_list('redemption_id', flat=True)), status='reserved',
        ).update(status='released', updated_at=timezone.now())

    @staticmethod
    def shown_on_bookings(booking_ids) -> dict:
        """The discount the customer sees on each of these bookings: {booking_id: {'discount', 'code', 'settled'}}, bookings
        without one left out. One query.

        A payment that succeeded keeps its discount, also after a refund: that is what was charged. Otherwise a discount
        shows while it is being paid: the booking's NEWEST pending payment holds a reserved use that is not yet stale (a
        newer payment without a code charges the full price, so it hides it). A failed or refused capture shows nothing.
        'settled' says the discount is part of Payment.settled_totals() for the booking."""
        from sunndari_apps.payments.models import Payment
        charged, newest_pending = {}, {}
        rows = Payment.objects.filter(
            models.Q(status__name='pending')
            | models.Q(paid_at__isnull=False, status__name__in=['paid', 'refunded', 'partially_refunded'],
                       promo_redemption__isnull=False),
            booking_id__in=booking_ids,
        ).order_by('payment_id').values(
            'booking_id', 'status__name', 'created_at', 'promo_redemption__status',
            'promo_redemption__discount_amount', 'promo_redemption__promo__code',
        )
        for row in rows:
            (newest_pending if row['status__name'] == 'pending' else charged)[row['booking_id']] = row
        cutoff = PromoRedemption.stale_cutoff()
        reserved = {
            booking_id: row for booking_id, row in newest_pending.items()
            if row['promo_redemption__status'] == 'reserved' and row['created_at'] >= cutoff
        }
        return {
            booking_id: {
                'discount': row['promo_redemption__discount_amount'], 'code': row['promo_redemption__promo__code'],
                'settled': row['status__name'] == 'paid' and row['promo_redemption__status'] in ('reserved', 'redeemed'),
            }
            for booking_id, row in {**reserved, **charged}.items()
        }

    @staticmethod
    def count_uses(redemptions) -> int:
        """How many uses of the code these rows are: one per single payment, and one per multi-booking checkout however many bookings
        it paid for."""
        return (redemptions.filter(order__isnull=True).count()
                + redemptions.filter(order__isnull=False).values('order_id').distinct().count())

    @staticmethod
    def release_for_payment(payment_id: int) -> None:
        """The payment took no money (it failed, or its capture could not be applied): a reserved use is freed."""
        PromoRedemption.objects.filter(payment_id=payment_id, status='reserved').update(
            status='released', updated_at=timezone.now())

    @staticmethod
    def release_unpaid_for_booking(booking_id: int) -> None:
        """The booking is cancelled: uses reserved by its unpaid attempts are freed. A paid payment's use is only given back
        once its refund has gone through (release_for_refund)."""
        PromoRedemption.objects.filter(payment__booking_id=booking_id, status='reserved').exclude(
            payment__status__name='paid').update(status='released', updated_at=timezone.now())

    @staticmethod
    def release_for_refund(payment_id: int) -> None:
        """The payment has been refunded: its use goes back to the customer, whether it was reserved or redeemed."""
        PromoRedemption.objects.filter(payment_id=payment_id, status__in=['reserved', 'redeemed']).update(
            status='released', updated_at=timezone.now())

    @staticmethod
    def blocking_use_of_other_payment(redemption: 'PromoRedemption'):
        """The live use of the same code by the same customer on a different payment (and a different checkout), if any."""
        others = PromoRedemption.objects.filter(
            promo_id=redemption.promo_id, customer_id=redemption.customer_id, status__in=['reserved', 'redeemed'],
        ).exclude(redemption_id=redemption.redemption_id)
        if redemption.order_id is not None:
            others = others.exclude(order_id=redemption.order_id)      # the other bookings of the same checkout share this use
        return others.first()

    @staticmethod
    def claim_for_payment(payment_id: int) -> None:
        """The payment is being applied as paid: its use becomes final. Idempotent. A use that had been released meanwhile
        (the attempt was replaced, or went stale) is taken back, because the discounted amount was in fact paid; an
        attempt that replaced it, still only reserved, gives way. Caller has checked there is no redeemed use elsewhere
        (PaymentSettlementService._decide)."""
        redemption = PromoRedemption.objects.filter(payment_id=payment_id).first()
        if redemption is None or redemption.status == 'redeemed':
            return
        other = PromoRedemption.blocking_use_of_other_payment(redemption)
        if other is not None:
            PromoRedemption.objects.filter(redemption_id=other.redemption_id, status='reserved').update(
                status='released', updated_at=timezone.now())
        PromoRedemption.objects.filter(redemption_id=redemption.redemption_id).update(
            status='redeemed', updated_at=timezone.now())


class CustomerPromoCode(PromoCode):
    """The customer codes, as their own section of the admin. The same table as PromoCode (no new data): the section
    only shows, and creates, codes whose audience is 'customer'."""

    class Meta:
        proxy = True
        verbose_name = 'customer promo code'
        verbose_name_plural = 'customer promo codes'
