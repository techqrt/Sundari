"""R12: the artist photographs the finished service, and the booking cannot be completed without that photo.

The photo is a picture of a customer, so it is kept private (no public URL), shown only to the booking's artist and its
customer, and stored without location or camera data. "Camera only" cannot be enforced by a server: it stays the app's rule."""
import io
import os
from datetime import timedelta

import numpy as np
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.customers.models import Booking, BookingCompletionProof
from sunndari_apps.notifications.models.notification import Notification
from tests.booking_proof import add_proof, proof_image_bytes, upload_proof
from tests.test_customers import (
    make_artist, make_booking, make_customer, make_location_type, make_package, make_sub_category, next_weekday, seed_booking_statuses,
)

UPLOAD = '/artists/bookings/completion_proof/upload/'
ARTIST_FILE = '/artists/bookings/completion_proof/file/'
CUSTOMER_FILE = '/customers/bookings/completion_proof/file/'
REQUEST = '/artists/bookings/completion_pin/request/'
VERIFY = '/artists/bookings/completion_pin/verify/'


class ProofBase(TestCase):

    def setUp(self):
        seed_booking_statuses()
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800140001')
        self.customer_client, self.customer = make_customer(phone_number='+919800140002')
        self.package = make_package(self.profile, sub_category=make_sub_category())
        self.location = make_location_type()

    def booking(self, status='in_progress', hour=10):
        return make_booking(
            self.customer, self.profile, self.package, self.location, next_weekday(2),
            f'{hour:02d}:00:00', f'{hour + 1:02d}:00:00', status_name=status,
        )

    def stored_bytes(self, booking_id):
        proof = BookingCompletionProof.objects.get(booking_id=booking_id)
        proof.photo.open('rb')
        try:
            return proof.photo.read()
        finally:
            proof.photo.close()

    def view(self, client, url, booking_id):
        response = client.get(url, {'booking_id': booking_id})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']


class UploadTest(ProofBase):

    def test_the_artist_uploads_a_photo_while_the_service_is_in_progress(self):
        booking = self.booking()
        response = upload_proof(self.artist_client, booking.booking_id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['message'], 'Completion photo uploaded')
        self.assertEqual(BookingCompletionProof.objects.filter(booking_id=booking.booking_id).count(), 1)
        self.assertEqual(Booking.objects.get(booking_id=booking.booking_id).status.name, 'in_progress')   # nothing else moves

    def test_a_phone_sized_photo_is_accepted_and_stored_small_without_location_data(self):
        booking = self.booking()
        exif = Image.Exif()
        gps = exif.get_ifd(0x8825)
        gps[1], gps[2], gps[3], gps[4] = 'N', (26.0, 50.0, 48.0), 'E', (80.0, 56.0, 46.0)
        array = np.random.default_rng(5).integers(0, 256, (3000, 4000, 3), dtype=np.uint8)
        buffer = io.BytesIO()
        Image.fromarray(array).save(buffer, format='JPEG', quality=92, exif=exif)
        original = buffer.getvalue()
        self.assertGreater(len(original), 5 * 1024 * 1024)
        response = upload_proof(self.artist_client, booking.booking_id, original, 'IMG_9001.jpg')
        self.assertEqual(response.status_code, 200, response.content)
        stored = self.stored_bytes(booking.booking_id)
        self.assertEqual((stored[:4], stored[8:12]), (b'RIFF', b'WEBP'))
        self.assertLess(len(stored), len(original))
        with Image.open(io.BytesIO(stored)) as image:
            self.assertEqual(dict(image.getexif()), {})                       # the home's position is not kept

    def test_a_second_upload_replaces_the_first_and_removes_the_old_file(self):
        booking = self.booking()
        upload_proof(self.artist_client, booking.booking_id, proof_image_bytes(colour=(255, 0, 0)))
        first = BookingCompletionProof.objects.get(booking_id=booking.booking_id)
        first_name, storage = first.photo.name, first.photo.storage
        self.assertTrue(storage.exists(first_name))
        self.assertEqual(upload_proof(self.artist_client, booking.booking_id, proof_image_bytes(colour=(0, 0, 255))).status_code, 200)
        self.assertEqual(BookingCompletionProof.objects.filter(booking_id=booking.booking_id).count(), 1)
        second = BookingCompletionProof.objects.get(booking_id=booking.booking_id)
        self.assertNotEqual(second.photo.name, first_name)
        self.assertFalse(storage.exists(first_name))                          # no stray copies of a customer's photo
        with Image.open(io.BytesIO(self.stored_bytes(booking.booking_id))) as image:
            self.assertEqual(image.convert('RGB').getpixel((5, 5))[2] > 150, True)

    def test_it_is_refused_unless_the_service_is_in_progress(self):
        for index, status in enumerate(('pending', 'confirmed', 'completed', 'cancelled', 'no_show')):
            booking = self.booking(status, hour=6 + index * 2)
            response = upload_proof(self.artist_client, booking.booking_id)
            self.assertEqual(response.status_code, 400, status)
            self.assertIn(Constants.completion_proof_not_allowed, response.json()['message'], status)
            self.assertFalse(BookingCompletionProof.exists_for(booking.booking_id), status)

    def test_only_the_bookings_own_artist_can_upload(self):
        booking = self.booking()
        other_client, _, _ = make_artist(phone_number='+919800140009')
        response = upload_proof(other_client, booking.booking_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.booking_not_found, response.json()['message'])
        self.assertEqual(upload_proof(self.customer_client, booking.booking_id).status_code, 400)
        self.assertEqual(upload_proof(APIClient(), booking.booking_id).status_code, 401)
        self.assertFalse(BookingCompletionProof.exists_for(booking.booking_id))

    def test_bad_ids_and_missing_photos_are_refused(self):
        booking = self.booking()
        for value in (999999, 0, -1, 'abc', ''):
            response = self.artist_client.put(UPLOAD, {'booking_id': value, 'photo': SimpleUploadedFile('a.jpg', proof_image_bytes(), content_type='image/jpeg')}, format='multipart')
            self.assertEqual(response.status_code, 400, value)
        missing = self.artist_client.put(UPLOAD, {'booking_id': booking.booking_id}, format='multipart')
        self.assertEqual(missing.status_code, 400)
        self.assertIn(Constants.file_required, missing.json()['message'])

    def test_files_that_are_not_images_are_refused_and_nothing_is_stored(self):
        booking = self.booking()
        good = proof_image_bytes(size=(400, 300))
        for name, data in (('cut.jpg', good[: len(good) // 2]), ('text.jpg', b'not an image'), ('empty.jpg', b''),
                           ('page.jpg', b'<html></html>'), ('vector.svg', b'<svg/>'), ('doc.pdf', b'%PDF-1.4 hello')):
            response = upload_proof(self.artist_client, booking.booking_id, data, name)
            self.assertEqual(response.status_code, 400, name)
        self.assertFalse(BookingCompletionProof.exists_for(booking.booking_id))

    def test_a_refused_replacement_keeps_the_earlier_photo(self):
        booking = self.booking()
        upload_proof(self.artist_client, booking.booking_id)
        before = self.stored_bytes(booking.booking_id)
        self.assertEqual(upload_proof(self.artist_client, booking.booking_id, b'garbage', 'x.jpg').status_code, 400)
        self.assertEqual(self.stored_bytes(booking.booking_id), before)

    def test_no_photo_can_be_added_after_completion_but_the_one_taken_stays(self):
        booking = self.booking()
        upload_proof(self.artist_client, booking.booking_id)
        Booking.objects.filter(booking_id=booking.booking_id).update(
            status=type(booking.status).objects.get(name='completed'))
        self.assertEqual(upload_proof(self.artist_client, booking.booking_id).status_code, 400)
        self.assertTrue(BookingCompletionProof.exists_for(booking.booking_id))


class CompletionGateTest(ProofBase):

    def test_tapping_complete_service_without_a_photo_is_refused_and_issues_no_pin(self):
        booking = self.booking()
        response = self.artist_client.put(REQUEST, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.completion_proof_required, response.json()['message'])
        self.assertIsNone(Booking.objects.get(booking_id=booking.booking_id).completion_pin)
        self.assertFalse(Notification.objects.filter(booking_id=booking.booking_id, type='completion_pin_ready').exists())

    def test_with_the_photo_the_flow_completes(self):
        booking = self.booking()
        self.assertEqual(upload_proof(self.artist_client, booking.booking_id).status_code, 200)
        self.assertEqual(self.artist_client.put(REQUEST, {'booking_id': booking.booking_id}, format='json').status_code, 200)
        pin = Booking.objects.get(booking_id=booking.booking_id).completion_pin
        done = self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': pin}, format='json')
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual(Booking.objects.get(booking_id=booking.booking_id).status.name, 'completed')

    def test_a_pin_that_already_exists_is_still_refused_without_a_photo(self):
        # A booking already in flight when this rule starts: the customer holds a PIN, but there is no photo yet.
        booking = self.booking()
        Booking.objects.filter(booking_id=booking.booking_id).update(completion_pin=4321, completion_pin_expiry=timezone.now() + timedelta(hours=2))
        response = self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': 4321}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.completion_proof_required, response.json()['message'])
        after = Booking.objects.get(booking_id=booking.booking_id)
        self.assertEqual((after.status.name, after.completion_pin_attempts), ('in_progress', 0))   # not a failed PIN attempt
        add_proof(booking.booking_id)
        self.assertEqual(self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': 4321}, format='json').status_code, 200)

    def test_the_missing_photo_is_reported_before_a_missing_pin(self):
        booking = self.booking()
        response = self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': 1111}, format='json')
        self.assertIn(Constants.completion_proof_required, response.json()['message'])

    def test_the_other_checks_still_apply_with_a_photo(self):
        booking = self.booking()
        add_proof(booking.booking_id)
        self.assertEqual(self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': 1111}, format='json').status_code, 400)  # no PIN requested
        self.artist_client.put(REQUEST, {'booking_id': booking.booking_id}, format='json')
        wrong = self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': 1}, format='json')
        self.assertEqual(wrong.status_code, 400)
        self.assertIn(Constants.completion_pin_invalid, wrong.json()['message'])
        self.assertEqual(Booking.objects.get(booking_id=booking.booking_id).status.name, 'in_progress')

    def test_a_photo_on_one_booking_does_not_unlock_another(self):
        one, two = self.booking(hour=8), self.booking(hour=12)
        add_proof(one.booking_id)
        self.assertEqual(self.artist_client.put(REQUEST, {'booking_id': two.booking_id}, format='json').status_code, 400)
        self.assertEqual(self.artist_client.put(REQUEST, {'booking_id': one.booking_id}, format='json').status_code, 200)

    def test_a_booking_cannot_be_completed_by_any_other_route(self):
        booking = self.booking()
        response = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking.booking_id, 'status': 'completed'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Booking.objects.get(booking_id=booking.booking_id).status.name, 'in_progress')

    def test_the_photo_can_be_replaced_after_the_pin_was_requested_and_the_flow_still_finishes(self):
        booking = self.booking()
        upload_proof(self.artist_client, booking.booking_id)
        self.artist_client.put(REQUEST, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(upload_proof(self.artist_client, booking.booking_id, proof_image_bytes(colour=(1, 2, 3))).status_code, 200)
        pin = Booking.objects.get(booking_id=booking.booking_id).completion_pin
        self.assertEqual(self.artist_client.put(VERIFY, {'booking_id': booking.booking_id, 'completion_pin': pin}, format='json').status_code, 200)


class PrivacyAndViewingTest(ProofBase):

    def setUp(self):
        super().setUp()
        self.booking_row = self.booking()
        self.bid = self.booking_row.booking_id
        upload_proof(self.artist_client, self.bid)

    def test_the_artist_and_the_customer_can_open_the_photo(self):
        for client, url in ((self.artist_client, ARTIST_FILE), (self.customer_client, CUSTOMER_FILE)):
            response = client.get(url, {'booking_id': self.bid})
            self.assertEqual(response.status_code, 200, url)
            body = b''.join(response.streaming_content)
            self.assertEqual((body[:4], body[8:12]), (b'RIFF', b'WEBP'))
            self.assertEqual(response['Content-Type'], 'image/webp')
            self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(response['Cache-Control'], 'private, no-store')
            self.assertIn("default-src 'none'", response['Content-Security-Policy'])

    def test_nobody_else_can_open_it(self):
        other_artist, _, _ = make_artist(phone_number='+919800140010')
        other_customer, _ = make_customer(phone_number='+919800140011')
        for client, url in ((other_artist, ARTIST_FILE), (other_customer, CUSTOMER_FILE),
                            (self.artist_client, CUSTOMER_FILE), (self.customer_client, ARTIST_FILE),
                            (other_customer, ARTIST_FILE), (other_artist, CUSTOMER_FILE)):
            response = client.get(url, {'booking_id': self.bid})
            self.assertEqual(response.status_code, 400, url)
            self.assertNotIn(b'RIFF', response.content)
        self.assertEqual(APIClient().get(ARTIST_FILE, {'booking_id': self.bid}).status_code, 401)
        self.assertEqual(APIClient().get(CUSTOMER_FILE, {'booking_id': self.bid}).status_code, 401)

    def test_a_booking_without_a_photo_or_unknown_booking_is_a_clean_refusal(self):
        bare = self.booking(hour=14)
        for booking_id in (bare.booking_id, 999999, 0, -3):
            self.assertEqual(self.artist_client.get(ARTIST_FILE, {'booking_id': booking_id}).status_code, 400, booking_id)
        self.assertEqual(self.artist_client.get(ARTIST_FILE, {'booking_id': 'abc'}).status_code, 400)
        self.assertEqual(self.artist_client.get(ARTIST_FILE).status_code, 400)

    def test_a_missing_file_on_disk_is_a_clean_refusal_not_a_server_error(self):
        proof = BookingCompletionProof.objects.get(booking_id=self.bid)
        proof.photo.storage.delete(proof.photo.name)
        for client, url in ((self.artist_client, ARTIST_FILE), (self.customer_client, CUSTOMER_FILE)):
            self.assertEqual(client.get(url, {'booking_id': self.bid}).status_code, 400)

    def test_the_photo_is_never_reachable_by_a_public_url(self):
        proof = BookingCompletionProof.objects.get(booking_id=self.bid)
        with self.assertRaises(ValueError):
            proof.photo.url                                                   # no URL exists for private storage
        self.assertTrue(os.path.abspath(proof.photo.path).startswith(os.path.abspath(settings.PRIVATE_MEDIA_ROOT)))
        self.assertFalse(os.path.abspath(proof.photo.path).startswith(os.path.abspath(settings.MEDIA_ROOT)))
        self.assertEqual(self.customer_client.get('/media/' + proof.photo.name).status_code, 404)

    def test_the_stored_name_does_not_reveal_the_client_file_name(self):
        upload_proof(self.artist_client, self.bid, proof_image_bytes(), 'Sunita_Verma_bride_house.jpg')
        name = BookingCompletionProof.objects.get(booking_id=self.bid).photo.name
        self.assertNotIn('Sunita', name)
        self.assertTrue(name.startswith(f'completion_proofs/booking_{self.bid}/'))
        self.assertTrue(name.endswith('.webp'))

    def test_the_django_admin_records_the_photo_but_never_shows_it(self):
        from django.contrib import admin as dj_admin
        from sunndari_apps.customers.admin import BookingCompletionProofAdmin
        model_admin = BookingCompletionProofAdmin(BookingCompletionProof, dj_admin.site)
        self.assertIn('photo', model_admin.exclude)
        self.assertNotIn('photo', model_admin.list_display)


class BookingResponseTest(ProofBase):

    def test_booking_responses_show_the_photo_once_it_exists(self):
        booking = self.booking()
        for client, url in ((self.artist_client, '/artists/bookings/get/'), (self.customer_client, '/customers/bookings/get/')):
            self.assertIsNone(self.view(client, url, booking.booking_id)['completionProof'], url)
        upload_proof(self.artist_client, booking.booking_id)
        artist = self.view(self.artist_client, '/artists/bookings/get/', booking.booking_id)['completionProof']
        customer = self.view(self.customer_client, '/customers/bookings/get/', booking.booking_id)['completionProof']
        self.assertEqual(artist['url'], f'{ARTIST_FILE}?booking_id={booking.booking_id}')
        self.assertEqual(customer['url'], f'{CUSTOMER_FILE}?booking_id={booking.booking_id}')
        for proof in (artist, customer):
            self.assertIn('uploadedAt', proof)

    def test_the_url_in_the_response_really_opens_the_photo_for_that_viewer(self):
        booking = self.booking()
        upload_proof(self.artist_client, booking.booking_id)
        customer = self.view(self.customer_client, '/customers/bookings/get/', booking.booking_id)['completionProof']
        self.assertEqual(self.customer_client.get(customer['url']).status_code, 200)

    def test_lists_mark_each_booking_on_its_own_and_cost_the_same_queries(self):
        with_photo, without = self.booking(hour=8), self.booking(hour=12)
        upload_proof(self.artist_client, with_photo.booking_id)

        def rows(client, url):
            with CaptureQueriesContext(connection) as ctx:
                response = client.get(url)
            self.assertEqual(response.status_code, 200, response.content)
            return {r['bookingId']: r for r in response.json()['data']['data']}, len(ctx)

        artist_rows, artist_queries = rows(self.artist_client, '/artists/bookings/get_all/')
        customer_rows, customer_queries = rows(self.customer_client, '/customers/bookings/get_all/')
        for listing in (artist_rows, customer_rows):
            self.assertIsNotNone(listing[with_photo.booking_id]['completionProof'])
            self.assertIsNone(listing[without.booking_id]['completionProof'])
        for hour in (14, 16, 18, 20):
            extra = self.booking(hour=hour)
            add_proof(extra.booking_id)
        self.assertEqual(rows(self.artist_client, '/artists/bookings/get_all/')[1], artist_queries)
        self.assertEqual(rows(self.customer_client, '/customers/bookings/get_all/')[1], customer_queries)

    def test_older_completed_bookings_without_a_photo_are_unaffected(self):
        old = self.booking('completed')
        self.assertIsNone(self.view(self.customer_client, '/customers/bookings/get/', old.booking_id)['completionProof'])
        self.assertEqual(self.view(self.customer_client, '/customers/bookings/get/', old.booking_id)['statusLabel'].split()[0], 'Completed')

    def test_deleting_a_booking_removes_its_photo_record(self):
        booking = self.booking()
        add_proof(booking.booking_id)
        Booking.objects.filter(booking_id=booking.booking_id).delete()
        self.assertFalse(BookingCompletionProof.objects.exists())
