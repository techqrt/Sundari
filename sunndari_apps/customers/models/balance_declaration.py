from django.db import models
from django.utils import timezone


class BookingBalanceDeclaration(models.Model):
    """One answer the artist gave about the rest of an advance-payment booking: received, or not received. Append-only,
    so a No that is later changed to a Yes keeps both. The booking itself only holds the latest answer; this is the
    history of who said what, when, and for how much. An answer is a declaration by the artist, not something the payment
    gateway confirmed."""

    declaration_id = models.AutoField(primary_key=True)
    booking = models.ForeignKey('customers.Booking', on_delete=models.CASCADE, related_name='balance_declarations')
    declared_by = models.ForeignKey(
        'authentication.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    received = models.BooleanField()
    # What was still owed when the artist answered.
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'booking_balance_declarations'
        ordering = ['declaration_id']

    def __str__(self):
        return f"Booking #{self.booking_id}: {'received' if self.received else 'not received'} ₹{self.amount}"
