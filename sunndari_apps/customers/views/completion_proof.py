import os

from django.http import FileResponse
from rest_framework import status
from rest_framework.response import Response

from sunndari_apps.common.uploads import SAFE_CONTENT_TYPES
from sunndari_apps.common.utils import Utils
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.models.completion_proof import BookingCompletionProof
from sunndari.constants import Constants


class CompletionProofView:
    """Streams a booking's completion photo to the booking's artist or to its customer: nobody else. The photo is a
    picture of a customer, so it sits in the private media area and is read only here, after the viewer is checked. Not
    wrapped in the JSON exception handler because it returns a file; every refusal is the usual 400 shape."""

    @staticmethod
    def _refuse(message: str) -> Response:
        return Response(
            status=status.HTTP_400_BAD_REQUEST,
            data=Utils.error_response_data(message='Value Error ' + message, error=[message]),
        )

    def file_extract(self, params, as_artist: bool):
        booking = Booking.objects.filter(booking_id=params.booking_id).values('booking_id', 'artist_id', 'customer_id').first()
        if not booking:
            return self._refuse(Constants.booking_not_found)
        if as_artist:
            artist_id = ArtistProfile.objects.filter(user_id=params.user_id).values_list('artist_id', flat=True).first()
            allowed = artist_id is not None and artist_id == booking['artist_id']
        else:
            allowed = booking['customer_id'] == params.user_id
        if not allowed:
            return self._refuse(Constants.booking_not_found)
        proof = BookingCompletionProof.objects.filter(booking_id=params.booking_id).first()
        if not proof or not proof.photo:
            return self._refuse(Constants.data_no_match)
        try:
            handle = proof.photo.storage.open(proof.photo.name, 'rb')
        except (FileNotFoundError, ValueError):
            return self._refuse(Constants.data_no_match)
        extension = os.path.splitext(proof.photo.name)[1].lower()
        safe_type = SAFE_CONTENT_TYPES.get(extension)
        response = FileResponse(handle, content_type=safe_type or 'application/octet-stream')
        disposition = 'inline' if safe_type else 'attachment'
        response['Content-Disposition'] = f'{disposition}; filename="completion_{proof.booking_id}{extension}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = "sandbox; default-src 'none'"
        response['Cache-Control'] = 'private, no-store'
        return response
