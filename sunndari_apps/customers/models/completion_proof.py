import os
import uuid

from django.db import models
from django.utils import timezone

from sunndari_apps.common.storage import PrivateMediaStorage


def completion_proof_upload_path(instance, filename):
    # Random name: never trust or expose the client's file name. The extension is the one the image optimiser chose.
    extension = os.path.splitext(filename)[1].lower()
    return f'completion_proofs/booking_{instance.booking_id}/{uuid.uuid4().hex}{extension}'


class BookingCompletionProof(models.Model):
    """The photo an artist takes of the finished service, before the booking can be completed. One per booking; the artist
    may replace it while the service is still in progress. It is a picture of a customer, so it lives in the private media
    area (never reachable by URL) and is shown only through views that check the viewer is the booking's artist or
    customer. Stored as the optimised, metadata-free image the apps' photo uploads produce (no location, no camera data)."""

    proof_id = models.AutoField(primary_key=True)
    booking = models.OneToOneField(
        'customers.Booking',
        on_delete=models.CASCADE,
        related_name='completion_proof',
    )
    photo = models.FileField(upload_to=completion_proof_upload_path, storage=PrivateMediaStorage())
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'booking_completion_proofs'

    def __str__(self):
        return f'Completion photo for booking #{self.booking_id}'

    @staticmethod
    def exists_for(booking_id: int) -> bool:
        return BookingCompletionProof.objects.filter(booking_id=booking_id).exists()

    @staticmethod
    def save_photo(booking_id: int, photo) -> 'BookingCompletionProof':
        """Adds the photo, or replaces the earlier one (the old file is removed from disk once the new one is saved)."""
        proof = BookingCompletionProof.objects.filter(booking_id=booking_id).first()
        if proof is None:
            return BookingCompletionProof.objects.create(booking_id=booking_id, photo=photo)
        previous = (proof.photo.storage, proof.photo.name) if proof.photo else None
        proof.photo = photo
        proof.save()
        if previous and previous[1] != proof.photo.name:
            previous[0].delete(previous[1])
        return proof
