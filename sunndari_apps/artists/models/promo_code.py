from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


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
            models.UniqueConstraint(
                fields=['promo', 'customer'], condition=models.Q(status__in=['reserved', 'redeemed']),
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


class CustomerPromoCode(PromoCode):
    """The customer codes, as their own section of the admin. The same table as PromoCode (no new data): the section
    only shows, and creates, codes whose audience is 'customer'."""

    class Meta:
        proxy = True
        verbose_name = 'customer promo code'
        verbose_name_plural = 'customer promo codes'
