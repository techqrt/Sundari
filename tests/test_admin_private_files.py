"""Admin edit pages for models with a private file (KYC documents, ticket attachments, original portfolio uploads) must
open. Private storage has no URL, so Django's normal file widget raised ValueError and the page returned 500 (seen live
on /admin/artists/artistdocument/81/change/). The file is shown as a link to an admin-only view instead."""
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import reverse

from sunndari_apps.artists.models import ArtistDocument, Portfolio
from sunndari_apps.help_center.models import SupportTicket, SupportTicketAttachment

from tests.test_customers import make_artist, make_sub_category

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


def change_url(obj):
    return reverse(f'admin:{obj._meta.app_label}_{obj._meta.model_name}_change', args=[obj.pk])


def file_url(obj, field):
    return reverse(f'admin:{obj._meta.app_label}_{obj._meta.model_name}_private_file', args=[obj.pk, field])


class PrivateFileAdminPagesTest(TestCase):

    def setUp(self):
        _, artist_user, self.artist = make_artist()
        self.document = ArtistDocument(artist=self.artist, document_type='id_proof', id_type='passport', document_number='XXXX1234')
        self.document.file.save('front.png', ContentFile(PNG), save=False)
        self.document.back_file.save('back.png', ContentFile(PNG), save=False)
        self.document.save()

        self.portfolio = Portfolio(artist=self.artist, media_type='image', sub_category=make_sub_category())
        self.portfolio.file.save('look.png', ContentFile(PNG), save=False)
        self.portfolio.original_file.save('look_original.png', ContentFile(PNG), save=False)
        self.portfolio.save()

        ticket = SupportTicket.objects.create(user=artist_user, issue_type=SupportTicket.ISSUE_TYPES[0][0], subject='Help', description='x')
        self.attachment = SupportTicketAttachment(ticket=ticket)
        self.attachment.file.save('shot.png', ContentFile(PNG), save=False)
        self.attachment.save()

        self.admin = get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x')

    def test_edit_pages_open_and_link_the_file(self):
        self.client.force_login(self.admin)
        for obj, fields in ((self.document, ('file', 'back_file')), (self.portfolio, ('original_file',)), (self.attachment, ('file',))):
            response = self.client.get(change_url(obj))
            self.assertEqual(response.status_code, 200, f'{obj._meta.model_name} edit page')
            for field in fields:
                self.assertContains(response, file_url(obj, field))
                opened = self.client.get(file_url(obj, field))
                self.assertEqual(opened.status_code, 200, f'{obj._meta.model_name}.{field}')
                self.assertEqual(b''.join(opened.streaming_content), PNG)
                self.assertEqual(opened['Content-Type'], 'image/png')
                self.assertIn('no-store', opened['Cache-Control'])

    def test_saving_the_edit_page_keeps_the_file(self):
        self.client.force_login(self.admin)
        before = self.document.file.name
        response = self.client.get(change_url(self.document))
        form = response.context['adminform'].form
        data = {name: form[name].value() or '' for name in form.fields}
        data.pop('created_at')
        data['created_at_0'] = self.document.created_at.strftime('%Y-%m-%d')   # the admin shows a date and a time box
        data['created_at_1'] = self.document.created_at.strftime('%H:%M:%S')
        data['rejection_reason'] = 'checked'
        saved = self.client.post(change_url(self.document), data)
        self.assertEqual(saved.status_code, 302, saved.context and saved.context['adminform'].form.errors)
        self.document.refresh_from_db()
        self.assertEqual((self.document.file.name, self.document.rejection_reason), (before, 'checked'))

    def test_files_are_not_served_to_someone_not_logged_in_to_the_admin(self):
        response = self.client.get(file_url(self.document, 'file'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/', response['Location'])

    def test_only_the_named_fields_are_served(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(file_url(self.portfolio, 'file')).status_code, 404)
        self.assertEqual(self.client.get(file_url(self.document, 'artist')).status_code, 404)

    def test_a_missing_file_gives_not_found_not_a_crash(self):
        self.client.force_login(self.admin)
        self.document.file.storage.delete(self.document.file.name)
        self.assertEqual(self.client.get(change_url(self.document)).status_code, 200)
        self.assertEqual(self.client.get(file_url(self.document, 'file')).status_code, 404)
