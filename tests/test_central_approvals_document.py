"""Centralized Approval Management, step 2 (documents): Approve and Reject on the page run the admin API's document verification, so the
result is the same: the status and reason, the notice to the artist, the refusal of a document that is already decided. A rejection must
give a reason, as the API requires. Tests that compare the two ways decide one document on the page and a twin through the API."""
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from sunndari_apps.artists.models import ArtistDocument
from sunndari_apps.notifications.models.notification import Notification
from tests.test_central_approvals_artist import API_APPROVE, PAGE, Base as ArtistBase

API_VERIFY = '/admin-panel/artists/documents/verify/'
DOC_NOTICES = ('document_approved', 'document_rejected')


class Base(ArtistBase):
    def pending_document(self):
        """An artist who completed onboarding, with the ID proof they uploaded still waiting for verification."""
        _, user, profile = self.pending_artist(kyc=False)
        return user, profile, ArtistDocument.objects.get(artist=profile, document_type='id_proof')

    def act_doc(self, document, action, note=None, **extra):
        data = {'page': 1, **({'note': note} if note is not None else {})}
        return self.client.post(reverse('admin_approvals_decide', args=['document', document.document_id, action]), data, **extra)

    def doc_state(self, document):
        document = ArtistDocument.objects.select_related('verification_status').get(pk=document.pk)
        notes = sorted(Notification.objects.filter(user_id=document.artist.user_id, type__in=DOC_NOTICES).values_list('type', 'title', 'message'))
        return {'status': document.verification_status.name, 'reason': document.rejection_reason, 'notes': notes}

    def pending_doc_ids(self):
        return [r.record_id for r in self.client.get(PAGE).context['rows'] if r.type_key == 'document']

    def api(self, document, decision, reason=''):
        return self.api_admin.put(API_VERIFY, {'document_id': document.document_id, 'decision': decision, 'reason': reason}, format='json')


class ApproveDocumentTest(Base):
    def test_approving_on_the_page_gives_the_same_result_as_the_admin_api(self):
        _, _, on_page = self.pending_document()
        _, _, via_api = self.pending_document()
        self.act_doc(on_page, 'approve')
        self.assertEqual(self.api(via_api, 'approved').status_code, 200)
        self.assertEqual(self.doc_state(on_page), self.doc_state(via_api))
        state = self.doc_state(on_page)
        self.assertEqual(state['status'], 'approved')
        self.assertEqual(state['notes'], [('document_approved', 'Document verified', 'Your identity document has been verified.')])

    def test_an_approved_document_leaves_the_list_and_the_page_confirms(self):
        _, _, document = self.pending_document()
        resp = self.act_doc(document, 'approve')
        self.assertNotIn(document.document_id, self.pending_doc_ids())
        self.assertIn(f'Document #{document.document_id} approved.', self.messages(resp))

    def test_a_second_approval_changes_nothing_and_sends_no_second_notice(self):
        _, _, document = self.pending_document()
        self.act_doc(document, 'approve')
        after_first = self.doc_state(document)
        resp = self.act_doc(document, 'approve')
        self.assertEqual(self.doc_state(document), after_first)
        self.assertEqual(len(after_first['notes']), 1)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_only_the_chosen_document_is_decided(self):
        _, _, one = self.pending_document()
        _, _, other = self.pending_document()
        self.act_doc(one, 'approve')
        self.assertEqual((self.doc_state(one)['status'], self.doc_state(other)['status']), ('approved', 'pending'))

    def test_verifying_the_id_proof_here_unlocks_the_artist_approval_here(self):
        _, _, profile = self.pending_artist(kyc=False)
        document = ArtistDocument.objects.get(artist=profile, document_type='id_proof')
        self.assertEqual(self.state(profile)['status'], 'pending')
        self.act(profile, 'approve')                                                  # refused: no verified ID proof yet
        self.assertEqual(self.state(profile)['status'], 'pending')
        self.act_doc(document, 'approve')
        self.act(profile, 'approve')
        self.assertEqual(self.state(profile)['status'], 'approved')

    def test_the_decision_is_written_to_the_admin_history_under_the_staff_member(self):
        _, _, document = self.pending_document()
        self.act_doc(document, 'approve')
        entry = LogEntry.objects.get(object_id=str(document.document_id), content_type__model='artistdocument')
        self.assertEqual(entry.user_id, self.staff.pk)
        self.assertIn('approved', entry.change_message)


class RejectDocumentTest(Base):
    def test_rejecting_on_the_page_gives_the_same_result_as_the_admin_api(self):
        _, _, on_page = self.pending_document()
        _, _, via_api = self.pending_document()
        self.act_doc(on_page, 'reject', note='Photo is blurry')
        self.assertEqual(self.api(via_api, 'rejected', 'Photo is blurry').status_code, 200)
        self.assertEqual(self.doc_state(on_page), self.doc_state(via_api))
        state = self.doc_state(on_page)
        self.assertEqual((state['status'], state['reason']), ('rejected', 'Photo is blurry'))
        self.assertEqual(state['notes'], [('document_rejected', 'Document rejected', 'Your document was rejected: Photo is blurry')])

    def test_a_rejection_without_a_reason_is_refused_as_the_api_does_and_nothing_changes(self):
        _, _, document = self.pending_document()
        before = self.doc_state(document)
        for note in (None, '', '   '):
            resp = self.act_doc(document, 'reject', note=note)
            self.assertTrue(any('reason is required' in m for m in self.messages(resp)))
        self.assertEqual(self.doc_state(document), before)
        self.assertEqual(self.api(document, 'rejected', '').status_code, 400)       # the API refuses it too
        self.assertIn(document.document_id, self.pending_doc_ids())

    def test_a_reason_over_the_api_limit_is_refused(self):
        _, _, document = self.pending_document()
        before = self.doc_state(document)
        resp = self.act_doc(document, 'reject', note='x' * 1001)
        self.assertEqual(self.doc_state(document), before)
        self.assertTrue(any('too long' in m for m in self.messages(resp)))

    def test_a_rejected_document_leaves_the_list(self):
        _, _, document = self.pending_document()
        self.act_doc(document, 'reject', note='Expired')
        self.assertNotIn(document.document_id, self.pending_doc_ids())

    def test_a_document_decided_in_the_meantime_cannot_be_decided_again_from_a_stale_page(self):
        _, _, document = self.pending_document()
        self.assertEqual(self.api(document, 'approved').status_code, 200)
        before = self.doc_state(document)
        resp = self.act_doc(document, 'reject', note='late')
        self.assertEqual(self.doc_state(document), before)
        self.assertEqual(before['status'], 'approved')
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_a_rejected_id_proof_keeps_the_artist_from_being_approved(self):
        _, _, profile = self.pending_artist(kyc=False)
        document = ArtistDocument.objects.get(artist=profile, document_type='id_proof')
        self.act_doc(document, 'reject', note='Unreadable')
        self.act(profile, 'approve')
        self.assertEqual(self.state(profile)['status'], 'pending')


class SafetyTest(Base):
    def test_a_get_and_a_post_without_csrf_cannot_decide(self):
        _, _, document = self.pending_document()
        before = self.doc_state(document)
        url = reverse('admin_approvals_decide', args=['document', document.document_id, 'approve'])
        self.assertEqual(self.client.get(url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {}).status_code, 403)
        self.assertEqual(self.doc_state(document), before)

    def test_anonymous_visitors_are_sent_to_login_and_nothing_changes(self):
        _, _, document = self.pending_document()
        before = self.doc_state(document)
        self.client.logout()
        resp = self.act_doc(document, 'approve')
        self.assertIn('/admin/login/', resp['Location'])
        self.assertEqual(self.doc_state(document), before)

    def test_each_type_needs_its_own_right_to_change(self):
        _, profile, document = self.pending_document()
        only_artists = get_user_model().objects.create_user(username='only_artists', email='asha@sundari.test', password='x', is_staff=True)
        only_artists.user_permissions.add(*Permission.objects.filter(codename__in=['view_artistprofile', 'change_artistprofile', 'view_artistdocument']))
        self.client.force_login(only_artists)
        before = self.doc_state(document)
        resp = self.act_doc(document, 'approve')
        self.assertEqual(self.doc_state(document), before)
        self.assertTrue(any('permission' in m for m in self.messages(resp)))
        page = self.client.get(PAGE).content.decode()
        self.assertIn(reverse('admin_approvals_decide', args=['artist', profile.artist_id, 'approve']), page)
        self.assertNotIn(reverse('admin_approvals_decide', args=['document', document.document_id, 'approve']), page)

    def test_a_staff_account_that_matches_no_admin_decides_nothing_when_there_are_several_admins(self):
        _, _, document = self.pending_document()
        from tests.test_admin_panel import make_admin_client
        make_admin_client(phone_number='+919400000803')
        self.client.force_login(get_user_model().objects.create_superuser(username='stranger', email='nobody@sundari.test', password='x'))
        before = self.doc_state(document)
        resp = self.act_doc(document, 'approve')
        self.assertEqual(self.doc_state(document), before)
        self.assertTrue(any('could not be matched' in m for m in self.messages(resp)))

    def test_an_unknown_document_is_reported_not_a_crash(self):
        resp = self.client.post(reverse('admin_approvals_decide', args=['document', 999999, 'approve']), {})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))


class PageTest(Base):
    def test_the_document_row_has_both_buttons_and_a_required_reason_while_the_artist_row_keeps_an_optional_one(self):
        _, profile, document = self.pending_document()
        html = self.client.get(PAGE).content.decode()
        for action in ('approve', 'reject'):
            self.assertIn(reverse('admin_approvals_decide', args=['document', document.document_id, action]), html)
        reject_form = html.split(reverse('admin_approvals_decide', args=['document', document.document_id, 'reject']))[1].split('</form>')[0]
        self.assertIn('required', reject_form)
        artist_form = html.split(reverse('admin_approvals_decide', args=['artist', profile.artist_id, 'reject']))[1].split('</form>')[0]
        self.assertNotIn('required', artist_form)

    def test_the_identity_number_and_the_file_are_not_on_the_list(self):
        _, _, document = self.pending_document()
        html = self.client.get(PAGE).content.decode()
        for secret in (document.document_number, document.document_number_encrypted, document.file.name):
            if secret:
                self.assertNotIn(secret, html)

    def test_the_original_document_screen_and_the_api_still_work(self):
        _, profile, document = self.pending_document()
        self.assertEqual(self.client.get(reverse('admin:artists_artistdocument_change', args=[document.pk])).status_code, 200)
        self.assertEqual(self.api(document, 'approved').status_code, 200)
