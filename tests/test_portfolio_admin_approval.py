"""The Django admin's bulk Approve / Reject actions on portfolio items."""
from datetime import timedelta

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sunndari_apps.artists.models import Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.notifications.models.notification import Notification
from tests.test_customers import make_artist, make_sub_category

CHANGELIST = 'admin:artists_portfolio_changelist'


class PortfolioApprovalAdminTest(TestCase):

    def setUp(self):
        for name in ('pending', 'approved', 'rejected'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name})
        self.admin_user = get_user_model().objects.create_superuser(username='pf-admin', email='p@example.com', password='x')
        self.client.force_login(self.admin_user)
        _, _, self.artist = make_artist(phone_number='+919200000091')
        self.sub = make_sub_category()

    def item(self, status='pending', **extra):
        fields = {'artist': self.artist, 'file': 'portfolios/a.webp', 'media_type': 'image', 'sub_category': self.sub,
                  'approval_status': ApprovalStatus.objects.get(name=status) if status else None, **extra}
        return Portfolio.objects.create(**fields)

    def run_action(self, action, *items):
        return self.client.post(reverse(CHANGELIST), {'action': action, '_selected_action': [i.pk for i in items]}, follow=True)

    def state(self, item):
        item.refresh_from_db()
        return item.approval_status.name if item.approval_status else None

    def test_the_list_offers_both_actions(self):
        self.item()
        page = self.client.get(reverse(CHANGELIST))
        self.assertContains(page, 'Approve selected portfolio items')
        self.assertContains(page, 'Reject selected portfolio items')

    def test_approve_changes_only_the_selected_items(self):
        first, second, untouched = self.item(), self.item(), self.item()
        page = self.run_action('approve_selected', first, second)
        self.assertEqual([self.state(i) for i in (first, second, untouched)], ['approved', 'approved', 'pending'])
        self.assertContains(page, '2 portfolio item(s) approved.')

    def test_reject_changes_only_the_selected_items_and_keeps_the_file(self):
        item, untouched = self.item(), self.item('approved')
        page = self.run_action('reject_selected', item)
        self.assertEqual((self.state(item), self.state(untouched)), ('rejected', 'approved'))
        self.assertEqual((item.file.name, item.is_active), ('portfolios/a.webp', True))
        self.assertContains(page, '1 portfolio item(s) rejected.')

    def test_a_decision_can_be_changed_either_way(self):
        item = self.item()
        for action, expected in (('approve_selected', 'approved'), ('reject_selected', 'rejected'), ('approve_selected', 'approved')):
            self.run_action(action, item)
            self.assertEqual(self.state(item), expected)

    def test_items_already_in_that_state_are_left_alone_and_reported(self):
        done, todo, none_yet = self.item('approved'), self.item(), self.item(None)
        old = timezone.now() - timedelta(days=5)
        Portfolio.objects.filter(pk__in=[done.pk, todo.pk]).update(updated_at=old)
        page = self.run_action('approve_selected', done, todo, none_yet)
        self.assertEqual([self.state(i) for i in (done, todo, none_yet)], ['approved'] * 3)
        self.assertContains(page, '2 portfolio item(s) approved. 1 already approved, left unchanged.')
        self.assertEqual(done.updated_at, old)
        self.assertGreater(todo.updated_at, old)

    def test_each_change_is_written_to_the_admin_history_once(self):
        item = self.item()
        self.run_action('approve_selected', item)
        self.run_action('approve_selected', item)
        entries = LogEntry.objects.filter(object_id=str(item.pk), user_id=self.admin_user.pk)
        self.assertEqual([e.change_message for e in entries], ['Portfolio item approved'])

    def test_videos_work_samples_and_hidden_items_keep_their_other_fields(self):
        video = self.item(media_type='video', processing_status='ready')
        sample = self.item(is_work_sample=True)
        hidden = self.item(is_active=False)
        self.run_action('approve_selected', video, sample, hidden)
        self.assertEqual([self.state(i) for i in (video, sample, hidden)], ['approved'] * 3)
        self.assertEqual((video.processing_status, sample.is_work_sample, hidden.is_active), ('ready', True, False))

    def test_the_artist_is_not_notified(self):
        before = Notification.objects.count()
        self.run_action('reject_selected', self.item())
        self.assertEqual(Notification.objects.count(), before)

    def test_a_missing_status_is_reported_and_nothing_changes(self):
        item = self.item()
        ApprovalStatus.objects.filter(name='rejected').delete()
        page = self.run_action('reject_selected', item)
        self.assertContains(page, 'approval status is missing')
        self.assertEqual(self.state(item), 'pending')

    def test_staff_who_may_only_view_cannot_approve(self):
        item = self.item()
        staff = get_user_model().objects.create_user(username='pf-viewer', password='x', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename='view_portfolio'))
        self.client.force_login(staff)
        page = self.run_action('approve_selected', item)
        self.assertNotContains(page, 'Approve selected portfolio items')
        self.assertEqual(self.state(item), 'pending')

    def test_anonymous_and_non_staff_users_cannot_approve(self):
        item = self.item()
        self.client.logout()
        self.run_action('approve_selected', item)
        self.client.force_login(get_user_model().objects.create_user(username='pf-plain', password='x'))
        self.run_action('approve_selected', item)
        self.assertEqual(self.state(item), 'pending')

    def test_the_pending_filter_finds_what_still_needs_review(self):
        waiting = self.item(caption='waiting-one')
        self.item('approved', caption='done-one')
        page = self.client.get(reverse(CHANGELIST), {'approval_status__status_id__exact': waiting.approval_status_id,
                                                     'is_work_sample__exact': '0'})
        self.assertEqual([i.pk for i in page.context['cl'].result_list], [waiting.pk])
