"""Centralized Approval Management, step 2 (brand requests): Approve and Reject on the page run the admin API's brand decision, so the result
is the same: an approval adds the brand to the list (once), a rejection adds nothing, the artist gets the notice, a decided request is
refused. The note is optional and at most 300 characters. Approving also needs the right to add a brand, since it creates one."""
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from sunndari_apps.artists.models import BrandRequest
from sunndari_apps.core.models.brand import Brand
from sunndari_apps.notifications.models.notification import Notification
from tests.test_central_approvals_artist import PAGE, Base as ArtistBase

API_DECIDE = '/admin-panel/brands/requests/decide/'
BRAND_NOTICES = ('brand_request_approved', 'brand_request_rejected')


class Base(ArtistBase):
    def brand_request(self, name='Kryolan', profile=None):
        if profile is None:
            if not hasattr(self, '_profile'):
                _, _, self._profile = self.pending_artist()
            profile = self._profile
        return BrandRequest.objects.create(artist=profile, name=name)

    def act_brand(self, request, action, note=None):
        data = {'page': 1, **({'note': note} if note is not None else {})}
        return self.client.post(reverse('admin_approvals_decide', args=['brand', request.request_id, action]), data)

    def brand_state(self, request):
        request = BrandRequest.objects.get(pk=request.pk)
        notes = list(Notification.objects.filter(user_id=request.artist.user_id, type__in=BRAND_NOTICES, message__contains=f'"{request.name}"').values_list('type', 'title', 'message'))
        return {'status': request.status, 'note': request.admin_note, 'decided': request.decided_at is not None, 'notes': notes,
                'brand_added': Brand.objects.filter(name=request.name).exists()}

    def api(self, request, decision, note=''):
        return self.api_admin.put(API_DECIDE, {'request_id': request.request_id, 'decision': decision, 'note': note}, format='json')

    def pending_request_ids(self):
        return [r.record_id for r in self.client.get(PAGE).context['rows'] if r.type_key == 'brand']


class ApproveBrandTest(Base):
    def test_approving_on_the_page_gives_the_same_result_as_the_admin_api(self):
        on_page, via_api = self.brand_request('Kryolan'), self.brand_request('Huda Beauty')
        self.act_brand(on_page, 'approve')
        self.assertEqual(self.api(via_api, 'approved').status_code, 200)
        page_state, api_state = self.brand_state(on_page), self.brand_state(via_api)
        for state, name in ((page_state, 'Kryolan'), (api_state, 'Huda Beauty')):
            state['notes'] = [(t, title, m.replace(name, 'NAME')) for t, title, m in state['notes']]
        self.assertEqual(page_state, api_state)
        self.assertEqual((page_state['status'], page_state['brand_added'], page_state['decided']), ('approved', True, True))
        self.assertEqual(page_state['notes'], [('brand_request_approved', 'Brand request approved', '"NAME" was added to the brand list.')])

    def test_the_brand_is_added_once_and_active(self):
        request = self.brand_request('Kryolan')
        self.act_brand(request, 'approve')
        self.assertEqual(list(Brand.objects.filter(name='Kryolan').values_list('is_active', flat=True)), [True])

    def test_a_brand_added_by_hand_in_the_meantime_is_not_duplicated(self):
        request = self.brand_request('Kryolan')
        Brand.objects.create(name='kryolan')
        resp = self.act_brand(request, 'approve')
        self.assertEqual(Brand.objects.filter(name__iexact='kryolan').count(), 1)
        self.assertEqual(self.brand_state(request)['status'], 'approved')
        self.assertIn(f'Brand request #{request.request_id} approved.', self.messages(resp))

    def test_an_approved_request_leaves_the_list(self):
        request = self.brand_request()
        self.act_brand(request, 'approve')
        self.assertNotIn(request.request_id, self.pending_request_ids())

    def test_a_second_approval_changes_nothing_and_sends_no_second_notice(self):
        request = self.brand_request()
        self.act_brand(request, 'approve')
        after_first = self.brand_state(request)
        resp = self.act_brand(request, 'approve')
        self.assertEqual(self.brand_state(request), after_first)
        self.assertEqual((len(after_first['notes']), Brand.objects.filter(name='Kryolan').count()), (1, 1))
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_only_the_chosen_request_is_decided(self):
        one, other = self.brand_request('Kryolan'), self.brand_request('Huda Beauty')
        self.act_brand(one, 'approve')
        self.assertEqual((self.brand_state(one)['status'], self.brand_state(other)['status'], self.brand_state(other)['brand_added']),
                         ('approved', 'pending', False))

    def test_the_decision_is_written_to_the_admin_history_under_the_staff_member(self):
        request = self.brand_request()
        self.act_brand(request, 'approve')
        entry = LogEntry.objects.get(object_id=str(request.request_id), content_type__model='brandrequest')
        self.assertEqual(entry.user_id, self.staff.pk)
        self.assertIn('approved', entry.change_message)


class RejectBrandTest(Base):
    def test_rejecting_on_the_page_gives_the_same_result_as_the_admin_api(self):
        on_page, via_api = self.brand_request('Kryolan'), self.brand_request('Huda Beauty')
        self.act_brand(on_page, 'reject', note='Not a real brand')
        self.assertEqual(self.api(via_api, 'rejected', 'Not a real brand').status_code, 200)
        page_state, api_state = self.brand_state(on_page), self.brand_state(via_api)
        for state, name in ((page_state, 'Kryolan'), (api_state, 'Huda Beauty')):
            state['notes'] = [(t, title, m.replace(name, 'NAME')) for t, title, m in state['notes']]
        page_state['brand_added'] = api_state['brand_added'] = None                 # compared below, each by its own name
        self.assertEqual(page_state, api_state)
        self.assertEqual((page_state['status'], page_state['note']), ('rejected', 'Not a real brand'))
        self.assertEqual(page_state['notes'], [('brand_request_rejected', 'Brand request rejected', '"NAME" was not added. Not a real brand')])
        self.assertFalse(Brand.objects.exists())

    def test_a_rejection_without_a_note_is_allowed_like_the_api(self):
        request = self.brand_request()
        self.act_brand(request, 'reject')
        state = self.brand_state(request)
        self.assertEqual((state['status'], state['notes'][0][2]), ('rejected', '"Kryolan" was not added.'))
        self.assertFalse(Brand.objects.exists())

    def test_a_note_over_the_300_character_limit_is_refused(self):
        request = self.brand_request()
        before = self.brand_state(request)
        resp = self.act_brand(request, 'reject', note='x' * 301)
        self.assertEqual(self.brand_state(request), before)
        self.assertTrue(any('too long' in m and '300' in m for m in self.messages(resp)))
        self.assertEqual(self.act_brand(request, 'reject', note='x' * 300).status_code, 302)
        self.assertEqual(self.brand_state(request)['status'], 'rejected')

    def test_a_request_decided_in_the_meantime_cannot_be_decided_again_from_a_stale_page(self):
        request = self.brand_request()
        self.assertEqual(self.api(request, 'approved').status_code, 200)
        before = self.brand_state(request)
        resp = self.act_brand(request, 'reject', note='late')
        self.assertEqual(self.brand_state(request), before)
        self.assertEqual(before['status'], 'approved')
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))


class SafetyTest(Base):
    def test_a_get_and_a_post_without_csrf_cannot_decide(self):
        request = self.brand_request()
        before = self.brand_state(request)
        url = reverse('admin_approvals_decide', args=['brand', request.request_id, 'approve'])
        self.assertEqual(self.client.get(url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {}).status_code, 403)
        self.assertEqual(self.brand_state(request), before)

    def test_anonymous_visitors_are_sent_to_login_and_nothing_changes(self):
        request = self.brand_request()
        before = self.brand_state(request)
        self.client.logout()
        resp = self.act_brand(request, 'approve')
        self.assertIn('/admin/login/', resp['Location'])
        self.assertEqual(self.brand_state(request), before)

    def test_staff_who_may_change_requests_but_not_add_brands_can_reject_but_not_approve(self):
        request, second = self.brand_request('Kryolan'), self.brand_request('Huda Beauty')
        clerk = get_user_model().objects.create_user(username='clerk', email='asha@sundari.test', password='x', is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=['view_brandrequest', 'change_brandrequest']))
        self.client.force_login(clerk)
        before = self.brand_state(request)
        resp = self.act_brand(request, 'approve')
        self.assertEqual(self.brand_state(request), before)
        self.assertFalse(Brand.objects.exists())
        self.assertTrue(any('permission to add' in m for m in self.messages(resp)))
        page = self.client.get(PAGE).content.decode()
        self.assertNotIn(reverse('admin_approvals_decide', args=['brand', request.request_id, 'approve']), page)
        self.assertIn(reverse('admin_approvals_decide', args=['brand', request.request_id, 'reject']), page)
        self.act_brand(second, 'reject', note='No')
        self.assertEqual(self.brand_state(second)['status'], 'rejected')

    def test_staff_who_may_only_view_cannot_decide(self):
        request = self.brand_request()
        viewer = get_user_model().objects.create_user(username='viewer', email='asha@sundari.test', password='x', is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename='view_brandrequest'))
        self.client.force_login(viewer)
        before = self.brand_state(request)
        for action in ('approve', 'reject'):
            self.act_brand(request, action)
        self.assertEqual(self.brand_state(request), before)
        self.assertNotIn('Reject</button>', self.client.get(PAGE).content.decode())

    def test_a_staff_account_that_matches_no_admin_decides_nothing_when_there_are_several_admins(self):
        request = self.brand_request()
        from tests.test_admin_panel import make_admin_client
        make_admin_client(phone_number='+919400000804')
        self.client.force_login(get_user_model().objects.create_superuser(username='stranger', email='nobody@sundari.test', password='x'))
        before = self.brand_state(request)
        resp = self.act_brand(request, 'approve')
        self.assertEqual(self.brand_state(request), before)
        self.assertTrue(any('could not be matched' in m for m in self.messages(resp)))

    def test_an_unknown_request_is_reported_not_a_crash(self):
        resp = self.client.post(reverse('admin_approvals_decide', args=['brand', 999999, 'approve']), {})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))


class PageTest(Base):
    def test_the_brand_row_has_both_buttons_and_an_optional_note_limited_to_300(self):
        request = self.brand_request()
        html = self.client.get(PAGE).content.decode()
        for action in ('approve', 'reject'):
            self.assertIn(reverse('admin_approvals_decide', args=['brand', request.request_id, action]), html)
        form = html.split(reverse('admin_approvals_decide', args=['brand', request.request_id, 'reject']))[1].split('</form>')[0]
        self.assertIn('maxlength="300"', form)
        self.assertNotIn('required', form)

    def test_the_other_types_keep_their_own_note_limits(self):
        _, _, profile = self.pending_artist(kyc=False)
        html = self.client.get(PAGE).content.decode()
        artist_form = html.split(reverse('admin_approvals_decide', args=['artist', profile.artist_id, 'reject']))[1].split('</form>')[0]
        self.assertIn('maxlength="1000"', artist_form)

    def test_the_original_brand_request_screen_and_the_api_still_work(self):
        request = self.brand_request()
        self.assertEqual(self.client.get(reverse('admin:artists_brandrequest_change', args=[request.pk])).status_code, 200)
        self.assertEqual(self.api(request, 'approved').status_code, 200)
