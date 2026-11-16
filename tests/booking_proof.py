import io

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from sunndari_apps.customers.models import BookingCompletionProof


def proof_image_bytes(size=(48, 32), colour=(180, 120, 90), image_format='JPEG') -> bytes:
    buffer = io.BytesIO()
    Image.new('RGB', size, colour).save(buffer, format=image_format)
    return buffer.getvalue()


def add_proof(booking_id: int) -> None:
    """The artist's completion photo, put in place directly. Completing a booking now needs one, so a test that is about
    something else (money, chat, PINs) calls this at the point the artist would have taken the photo."""
    if not BookingCompletionProof.exists_for(booking_id):
        BookingCompletionProof.save_photo(booking_id, ContentFile(proof_image_bytes(image_format='WEBP'), name='proof.webp'))


def upload_proof(artist_client, booking_id: int, data: bytes = None, name: str = 'proof.jpg'):
    """The same, through the real endpoint."""
    return artist_client.put('/artists/bookings/completion_proof/upload/', {
        'booking_id': booking_id, 'photo': SimpleUploadedFile(name, proof_image_bytes() if data is None else data, content_type='image/jpeg'),
    }, format='multipart')
