"""Centralized Approval Management, step 2 (portfolio items): Approve and Reject on the page run the same code as the portfolio admin's
"Approve / Reject selected" actions (artists/portfolio_review.py), so the result is the same: the status changes and nothing else, the artist is
not notified, a video that is not ready cannot be approved, and an item already in that state is left alone. Like the bulk action, it acts as the
logged-in Django staff member and needs no matching Sundari admin. Tests that compare the two ways decide one item on the page and a twin with
the bulk action."""
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from sunndari_apps.artists.models import Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.notifications.models.notification import Notification
from tests.test_central_approvals_artist import PAGE, Base as ArtistBase
from tests.test_customers import make_sub_category

CHANGELIST = 'admin:artists_portfolio_changelist'


class Base(ArtistBase):
    def item(self, **extra):
        if not hasattr(self, '_owner'):
            _, self._owner_user, self._owner = self.pending_artist()
            self._sub = make_sub_category()
        values = {'artist': self._owner, 'file': 'p/x.jpg', 'media_type': 'image', 'sub_category': self._sub, 'approval_status': ApprovalStatus.objects.get(name='pending'),
                  'caption': 'Bridal look', **extra}
        return Portfolio.objects.create(**values)

    def act_item(self, item, action, note=None):
        data = {'page': 1, **({'note': note} if note is not None else {})}
        return self.client.post(reverse('admin_approvals_decide', args=['portfolio', item.portfolio_id, action]), data)

    def bulk(self, action, *items):
        return self.client.post(reverse(CHANGELIST), {'action': action, '_selected_action': [i.pk for i in items]}, follow=True)

    def item_state(self, item):
        row = Portfolio.objects.select_related('approval_status').get(pk=item.pk)
        return {'status': row.approval_status.name, 'caption': row.caption, 'active': row.is_active, 'sample': row.is_work_sample, 'order': row.sort_order,
                'file': row.file.name, 'processing': row.processing_status}

    def notices(self):
        return Notification.objects.filter(user_id=self._owner.user_id).exclude(type__in=('artist_approved',)).count()

    def waiting_ids(self):
        return [r.record_id for r in self.client.get(PAGE).context['rows'] if r.type_key == 'portfolio']


class ApproveItemTest(Base):
    def test_approving_on_the_page_gives_the_same_result_as_the_bulk_action(self):
        on_page, via_bulk = self.item(), self.item()
        self.act_item(on_page, 'approve')
        self.bulk('approve_selected', via_bulk)
        self.assertEqual(self.item_state(on_page), self.item_state(via_bulk))
        self.assertEqual(self.item_state(on_page)['status'], 'approved')

    def test_only_the_status_changes_and_the_artist_is_not_notified(self):
        item = self.item()
        before_state, before_notices = self.item_state(item), self.notices()
        self.act_item(item, 'approve')
        after = self.item_state(item)
        self.assertEqual({k: v for k, v in after.items() if k != 'status'}, {k: v for k, v in before_state.items() if k != 'status'})
        self.assertEqual(self.notices(), before_notices)

    def test_an_approved_item_leaves_the_list_and_the_page_confirms(self):
        item = self.item()
        resp = self.act_item(item, 'approve')
        self.assertNotIn(item.portfolio_id, self.waiting_ids())
        self.assertIn(f'Portfolio #{item.portfolio_id} approved.', self.messages(resp))

    def test_a_note_sent_anyway_is_ignored(self):
        item = self.item()
        self.act_item(item, 'approve', note='whatever')
        self.assertEqual(self.item_state(item)['status'], 'approved')

    def test_a_second_approval_changes_nothing(self):
        item = self.item()
        self.act_item(item, 'approve')
        after_first = self.item_state(item)
        resp = self.act_item(item, 'approve')
        self.assertEqual(self.item_state(item), after_first)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_only_the_chosen_item_is_decided(self):
        one, other = self.item(), self.item()
        self.act_item(one, 'approve')
        self.assertEqual((self.item_state(one)['status'], self.item_state(other)['status']), ('approved', 'pending'))

    def test_a_video_that_is_not_ready_cannot_be_approved_but_can_be_rejected(self):
        for processing in ('pending', 'failed'):
            video = self.item(media_type='video', processing_status=processing, file='')
            resp = self.act_item(video, 'approve')
            self.assertEqual(self.item_state(video)['status'], 'pending')
            self.assertTrue(any('still being processed' in m for m in self.messages(resp)))
            self.act_item(video, 'reject')
            self.assertEqual(self.item_state(video)['status'], 'rejected')

    def test_a_video_that_is_ready_can_be_approved(self):
        video = self.item(media_type='video', processing_status='ready')
        self.act_item(video, 'approve')
        self.assertEqual(self.item_state(video)['status'], 'approved')

    def test_one_history_entry_is_written_under_the_staff_member(self):
        item = self.item()
        self.act_item(item, 'approve')
        entries = LogEntry.objects.filter(object_id=str(item.portfolio_id), content_type__model='portfolio')
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries.get().user_id, self.staff.pk)
        self.assertIn('approved', entries.get().change_message)


class RejectItemTest(Base):
    def test_rejecting_on_the_page_gives_the_same_result_as_the_bulk_action(self):
        on_page, via_bulk = self.item(), self.item()
        before = self.notices()
        self.act_item(on_page, 'reject')
        self.bulk('reject_selected', via_bulk)
        self.assertEqual(self.item_state(on_page), self.item_state(via_bulk))
        self.assertEqual(self.item_state(on_page)['status'], 'rejected')
        self.assertEqual(self.notices(), before)

    def test_a_rejected_item_leaves_the_list(self):
        item = self.item()
        self.act_item(item, 'reject')
        self.assertNotIn(item.portfolio_id, self.waiting_ids())

    def test_an_item_decided_in_the_meantime_cannot_be_decided_again_from_a_stale_page(self):
        item = self.item()
        self.bulk('approve_selected', item)
        before = self.item_state(item)
        resp = self.act_item(item, 'reject')
        self.assertEqual(self.item_state(item), before)
        self.assertEqual(before['status'], 'approved')
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_an_item_the_artist_has_hidden_is_not_waiting_and_cannot_be_decided(self):
        item = self.item(is_active=False)
        resp = self.act_item(item, 'approve')
        self.assertEqual(self.item_state(item)['status'], 'pending')
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))


class SafetyTest(Base):
    def test_a_get_and_a_post_without_csrf_cannot_decide(self):
        item = self.item()
        before = self.item_state(item)
        url = reverse('admin_approvals_decide', args=['portfolio', item.portfolio_id, 'approve'])
        self.assertEqual(self.client.get(url).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url, {}).status_code, 403)
        self.assertEqual(self.item_state(item), before)

    def test_anonymous_visitors_are_sent_to_login_and_nothing_changes(self):
        item = self.item()
        before = self.item_state(item)
        self.client.logout()
        resp = self.act_item(item, 'approve')
        self.assertIn('/admin/login/', resp['Location'])
        self.assertEqual(self.item_state(item), before)

    def test_staff_who_may_only_view_cannot_decide_and_see_no_buttons(self):
        item = self.item()
        viewer = get_user_model().objects.create_user(username='viewer', password='x', is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename='view_portfolio'))
        self.client.force_login(viewer)
        before = self.item_state(item)
        resp = self.act_item(item, 'approve')
        self.assertEqual(self.item_state(item), before)
        self.assertTrue(any('permission' in m for m in self.messages(resp)))
        self.assertNotIn(reverse('admin_approvals_decide', args=['portfolio', item.portfolio_id, 'approve']), self.client.get(PAGE).content.decode())

    def test_like_the_bulk_action_it_needs_no_matching_sundari_admin(self):
        from tests.test_admin_panel import make_admin_client
        item = self.item()
        make_admin_client(phone_number='+919400000805')                        # two admins and a staff email that matches neither
        self.client.force_login(get_user_model().objects.create_superuser(username='stranger', email='nobody@sundari.test', password='x'))
        self.act_item(item, 'approve')
        self.assertEqual(self.item_state(item)['status'], 'approved')

    def test_an_unknown_item_is_reported_not_a_crash(self):
        resp = self.client.post(reverse('admin_approvals_decide', args=['portfolio', 999999, 'approve']), {})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_a_missing_approval_status_is_reported_and_changes_nothing(self):
        item = self.item()
        ApprovalStatus.objects.filter(name='rejected').delete()
        resp = self.act_item(item, 'reject')
        self.assertEqual(self.item_state(item)['status'], 'pending')
        self.assertTrue(any('seed_core' in m for m in self.messages(resp)))


class PageTest(Base):
    def test_the_portfolio_row_has_both_buttons_and_no_note_box_while_artist_rows_keep_theirs(self):
        item = self.item()
        html = self.client.get(PAGE).content.decode()
        for action in ('approve', 'reject'):
            self.assertIn(reverse('admin_approvals_decide', args=['portfolio', item.portfolio_id, action]), html)
        form = html.split(reverse('admin_approvals_decide', args=['portfolio', item.portfolio_id, 'reject']))[1].split('</form>')[0]
        self.assertNotIn('name="note"', form)
        artist_form = html.split(reverse('admin_approvals_decide', args=['artist', self._owner.artist_id, 'reject']))[1].split('</form>')[0]
        self.assertIn('name="note"', artist_form)

    def test_the_original_portfolio_screen_and_bulk_actions_still_work(self):
        item = self.item()
        self.assertEqual(self.client.get(reverse('admin:artists_portfolio_change', args=[item.pk])).status_code, 200)
        self.bulk('approve_selected', item)
        self.assertEqual(self.item_state(item)['status'], 'approved')
