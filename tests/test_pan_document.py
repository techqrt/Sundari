"""PAN number and PAN photo, taken at the same place as the Aadhaar / ID proof
(POST /artists/documents/create/ with document_type=pan)."""
import os

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from sunndari_apps.artists.models.document import ArtistDocument
from sunndari_apps.common.crypto import decrypt_text
from tests.test_artists import get_artist_profile, make_authenticated_client, make_image_bytes

URL = '/artists/documents/create/'


def image(name='f.png'):
    return SimpleUploadedFile(name, make_image_bytes('PNG'), content_type='image/png')


class PanDocumentTest(TestCase):
    def setUp(self):
        self.client, self.user = make_authenticated_client(phone_number='+919000009901')

    def _pan(self, number='ABCDE1234F', **extra):
        payload = {'document_type': 'pan', 'document_number': number, 'file': image(), **extra}
        return self.client.post(URL, payload, format='multipart')

    def _id_proof(self):
        return self.client.post(URL, {
            'document_type': 'id_proof', 'id_type': 'aadhaar', 'document_number': '234567890123',
            'file': image(), 'back_file': image('b.png'),
        }, format='multipart')

    def test_pan_number_and_photo_are_saved(self):
        resp = self._pan()
        self.assertEqual(resp.status_code, 201, resp.data)
        doc = ArtistDocument.objects.get(document_id=resp.data['data']['document_id'])
        self.assertEqual(doc.document_type, 'pan')
        self.assertIsNone(doc.id_type)
        self.assertTrue(doc.file)
        self.assertEqual(doc.verification_status.name, 'pending')

    def test_number_is_masked_for_display_and_encrypted_in_storage(self):
        doc = ArtistDocument.objects.get(document_id=self._pan('abcde1234f').data['data']['document_id'])
        self.assertEqual(doc.document_number, 'XXXXXX234F')
        self.assertNotIn('ABCDE', doc.document_number)
        self.assertNotIn('ABCDE1234F', doc.document_number_encrypted)
        self.assertEqual(decrypt_text(doc.document_number_encrypted), 'ABCDE1234F')

    def test_spaces_and_lower_case_are_normalised(self):
        doc = ArtistDocument.objects.get(document_id=self._pan(' abcde 1234 f ').data['data']['document_id'])
        self.assertEqual(decrypt_text(doc.document_number_encrypted), 'ABCDE1234F')

    def test_invalid_numbers_are_refused_and_nothing_is_stored(self):
        for bad in ['ABCDE12345', '12345ABCDF', 'ABCD1234FG', 'ABCDE1234', 'ABCDE1234FF', 'ABC-DE1234F-X']:
            resp = self._pan(bad)
            self.assertEqual(resp.status_code, 400, bad)
        self.assertEqual(ArtistDocument.objects.count(), 0)

    def test_number_and_photo_are_both_required(self):
        no_number = self.client.post(URL, {'document_type': 'pan', 'file': image()}, format='multipart')
        self.assertEqual(no_number.status_code, 400)
        no_photo = self.client.post(URL, {'document_type': 'pan', 'document_number': 'ABCDE1234F'}, format='multipart')
        self.assertEqual(no_photo.status_code, 400)
        self.assertEqual(ArtistDocument.objects.count(), 0)

    def test_id_type_and_back_image_are_not_accepted_for_pan(self):
        self.assertEqual(self._pan(id_type='aadhaar').status_code, 400)
        self.assertEqual(self._pan(back_file=image('b.png')).status_code, 400)
        self.assertEqual(ArtistDocument.objects.count(), 0)

    def test_new_pan_replaces_the_old_one_and_deletes_its_file(self):
        first = ArtistDocument.objects.get(document_id=self._pan('ABCDE1234F').data['data']['document_id'])
        first_path = os.path.join(settings.PRIVATE_MEDIA_ROOT, first.file.name)
        self.assertTrue(os.path.exists(first_path))
        self._pan('PQRST6789U')
        rows = ArtistDocument.objects.filter(artist=get_artist_profile(self.user), document_type='pan')
        self.assertEqual(rows.count(), 1)
        self.assertEqual(decrypt_text(rows.first().document_number_encrypted), 'PQRST6789U')
        self.assertFalse(os.path.exists(first_path))

    def test_pan_and_id_proof_live_side_by_side(self):
        self.assertEqual(self._id_proof().status_code, 201)
        self.assertEqual(self._pan().status_code, 201)
        # A new PAN must not remove the ID proof, and a new ID proof must not remove the PAN.
        self._pan('PQRST6789U')
        self._id_proof()
        types = sorted(ArtistDocument.objects.filter(
            artist=get_artist_profile(self.user)).values_list('document_type', flat=True))
        self.assertEqual(types, ['id_proof', 'pan'])

    def test_pan_does_not_count_as_the_required_id_proof(self):
        from sunndari_apps.artists.models.document import ArtistDocument as Doc
        artist_id = get_artist_profile(self.user).artist_id
        self._pan()
        self.assertFalse(Doc.has_type(artist_id=artist_id, document_type='id_proof'))

    def test_pan_is_returned_in_the_documents_list_masked_with_a_private_photo_route(self):
        document_id = self._pan().data['data']['document_id']
        resp = self.client.get('/artists/documents/get_all/')
        self.assertEqual(resp.status_code, 200)
        rows = [r for r in resp.data['data']['data'] if r['documentId'] == document_id]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['documentType'], 'pan')
        self.assertEqual(row['documentNumber'], 'XXXXXX234F')
        self.assertEqual(row['fileUrl'], f'/artists/documents/file/?document_id={document_id}')
        self.assertIsNone(row['backFileUrl'])
        self.assertNotIn('ABCDE1234F', str(resp.data))

    def test_owner_can_download_the_pan_photo_and_a_stranger_cannot(self):
        document_id = self._pan().data['data']['document_id']
        mine = self.client.get(f'/artists/documents/file/?document_id={document_id}')
        self.assertEqual(mine.status_code, 200)
        stranger, _ = make_authenticated_client(phone_number='+919000009902')
        theirs = stranger.get(f'/artists/documents/file/?document_id={document_id}')
        self.assertEqual(theirs.status_code, 400)

    def test_owner_can_delete_the_pan_and_its_file_goes_with_it(self):
        doc = ArtistDocument.objects.get(document_id=self._pan().data['data']['document_id'])
        path = os.path.join(settings.PRIVATE_MEDIA_ROOT, doc.file.name)
        resp = self.client.delete(f'/artists/documents/delete/?document_id={doc.document_id}')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(os.path.exists(path))
        self.assertFalse(ArtistDocument.objects.filter(document_id=doc.document_id).exists())

    def test_a_non_image_is_refused_as_pan_photo(self):
        bad = SimpleUploadedFile('x.html', b'<script>1</script>', content_type='text/html')
        resp = self.client.post(URL, {'document_type': 'pan', 'document_number': 'ABCDE1234F', 'file': bad},
                                format='multipart')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(ArtistDocument.objects.count(), 0)
