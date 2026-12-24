"""When an artist finishes onboarding, every active admin gets a notification (once per review round), and the Django admin shows
them in a bell with an unread badge, a list that links to the artist, and mark-read. Partial or failed submissions notify nobody."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sunndari_apps.artists.admin_notification import TYPE, notify_admins_onboarding_completed
from sunndari_apps.artists.models import ArtistProfile
from sunndari_apps.core.models import ApprovalStatus
from sunndari_apps.notifications.models.notification import Notification

from tests.test_customers import make_artist, make_user
from tests.test_help_center import make_admin


def rows():
    return Notification.objects.filter(type=TYPE)


class NotifyAdminsTest(TestCase):
    def setUp(self):
        _, self.admin_a = make_admin('+919600000001', 'Admin A')
        _, self.admin_b = make_admin('+919600000002', 'Admin B')
        _, self.inactive = make_admin('+919600000003', 'Gone Admin')
        self.inactive.is_active = False
        self.inactive.save()
        self.customer = make_user('+919600000004', 'customer', 'Cust')
        _, self.artist_user, _ = make_artist(phone_number='+919600000005', name='Asha Verma', approved=False)
        self.profile = ArtistProfile.objects.get(user_id=self.artist_user.user_id)
        ApprovalStatus.objects.get_or_create(name='pending')
        ArtistProfile.submit_for_review(self.artist_user.user_id)

    def notify(self):
        with self.captureOnCommitCallbacks(execute=True):
            notify_admins_onboarding_completed(self.profile.artist_id)

    def test_every_active_admin_gets_one_with_the_artist_name_and_id(self):
        self.notify()
        self.assertEqual(sorted(rows().values_list('user_id', flat=True)), sorted([self.admin_a.user_id, self.admin_b.user_id]))
        message = rows().first().message
        self.assertIn('Asha Verma', message)
        self.assertIn(f'Artist ID: {self.profile.artist_id}', message)
        self.assertIn('awaiting approval', message)
        self.assertEqual(rows().first().reference_id, self.profile.artist_id)

    def test_nobody_but_admins_gets_one(self):
        self.notify()
        self.assertFalse(rows().filter(user_id__in=[self.customer.user_id, self.artist_user.user_id, self.inactive.user_id]).exists())

    def test_a_repeated_call_does_not_duplicate(self):
        self.notify()
        self.notify()
        self.assertEqual(rows().count(), 2)

    def test_a_new_review_round_after_a_rejection_notifies_again(self):
        self.notify()
        ArtistProfile.reject(self.profile.artist_id, 'blurry photo')
        ArtistProfile.submit_for_review(self.artist_user.user_id)
        self.notify()
        self.assertEqual(rows().count(), 4)

    def test_an_artist_who_is_not_waiting_for_review_notifies_nobody(self):
        ArtistProfile.reject(self.profile.artist_id, 'no')
        self.notify()
        self.assertEqual(rows().count(), 0)


class BellTest(TestCase):
    def setUp(self):
        _, self.admin_a = make_admin('+919600000011', 'Admin A')
        _, self.admin_b = make_admin('+919600000012', 'Admin B')
        _, artist_user, _ = make_artist(phone_number='+919600000013', name='Meera <b>Shah</b>', approved=False)
        self.profile = ArtistProfile.objects.get(user_id=artist_user.user_id)
        ApprovalStatus.objects.get_or_create(name='pending')
        ArtistProfile.submit_for_review(artist_user.user_id)
        with self.captureOnCommitCallbacks(execute=True):
            notify_admins_onboarding_completed(self.profile.artist_id)
        self.url = reverse('admin_bell_list')

    def login_staff(self):
        self.client.force_login(get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x'))

    def test_anonymous_and_non_staff_are_refused(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_bell_read')).status_code, 403)
        self.client.force_login(get_user_model().objects.create_user(username='plain', password='x'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(reverse('admin_bell_read')).status_code, 403)
        self.assertEqual(rows().filter(is_read=True).count(), 0)

    def test_the_list_shows_the_artist_once_with_name_id_time_and_link(self):
        self.login_staff()
        data = self.client.get(self.url).json()
        self.assertEqual(data['unread'], 1)                  # one artist, though two admins hold a copy
        item = data['items'][0]
        self.assertEqual(item['artistId'], self.profile.artist_id)
        self.assertEqual(item['artistName'], 'Meera <b>Shah</b>')
        self.assertIn('awaiting approval', item['message'])
        self.assertTrue(item['createdAt'])
        self.assertFalse(item['isRead'])
        self.assertEqual(item['url'], reverse('admin:artists_artistprofile_change', args=[self.profile.artist_id]))
        self.assertEqual(self.client.get(item['url']).status_code, 200)

    def test_it_stays_after_a_reload_until_read(self):
        self.login_staff()
        self.assertEqual(self.client.get(self.url).json()['unread'], 1)
        self.assertEqual(self.client.get(self.url).json()['unread'], 1)

    def test_reading_one_artist_marks_every_admins_copy_read(self):
        self.login_staff()
        response = self.client.post(reverse('admin_bell_read'), {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rows().filter(is_read=False).count(), 0)
        data = self.client.get(self.url).json()
        self.assertEqual(data['unread'], 0)
        self.assertEqual(len(data['items']), 1)              # still listed, now read

    def test_mark_all_read_and_bad_input(self):
        self.login_staff()
        self.assertEqual(self.client.post(reverse('admin_bell_read'), {'artist_id': 'x'}).status_code, 400)
        self.assertEqual(rows().filter(is_read=False).count(), 2)
        self.client.post(reverse('admin_bell_read'))
        self.assertEqual(rows().filter(is_read=False).count(), 0)

    def test_reading_needs_post(self):
        self.login_staff()
        self.assertEqual(self.client.get(reverse('admin_bell_read')).status_code, 405)

    def test_the_admin_pages_load_the_bell_script(self):
        self.login_staff()
        html = self.client.get(reverse('admin:index')).content.decode()
        self.assertIn('notifications/admin_bell.js', html)
        self.assertIn('logout', html)                        # the script only starts on a signed-in page, found by this link

    def test_the_script_is_found_by_staticfiles(self):
        from django.contrib.staticfiles import finders
        self.assertTrue(finders.find('notifications/admin_bell.js'))


class SubmissionEndpointTest(TestCase):
    """Through the real submit endpoint, not the helper: only a complete submission, the first of a round, notifies."""
    SUBMIT = '/artists/onboarding/submit/'

    def setUp(self):
        from unittest.mock import patch
        from tests.test_artists import complete_onboarding_steps, make_authenticated_client
        from tests.test_customers import seed_payment_statuses
        seed_payment_statuses()
        for name in ('pending', 'approved', 'rejected'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name.title()})
        for patcher in (patch('sunndari_apps.notifications.utils.FirebaseUtils._ensure_initialized'),
                        patch('sunndari_apps.notifications.utils.NotificationFirebaseUtils.sync_notification')):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.admin_user = make_user('+919600000021', 'admin', 'Admin')
        self.client_a, self.user_a = make_authenticated_client(phone_number='+919600000022')
        self.client_b, self.user_b = make_authenticated_client(phone_number='+919600000023')
        self.profile_a = complete_onboarding_steps(self.client_a, self.user_a, pay_fee=False)
        ArtistProfile.objects.filter(pk=self.profile_a.pk).update(display_name='Meera Patel')

    def submit(self, client):
        with self.captureOnCommitCallbacks(execute=True):
            return client.post(self.SUBMIT, {}, format='json')

    def test_a_partly_finished_artist_is_refused_and_nobody_is_notified(self):
        response = self.submit(self.client_b)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(rows().count(), 0)

    def test_a_complete_submission_notifies_the_admin_once_even_when_repeated(self):
        self.assertEqual(self.submit(self.client_a).status_code, 200)
        self.assertEqual(rows().count(), 1)
        note = rows().get()
        self.assertEqual(note.user_id, self.admin_user.user_id)
        self.assertIn('Meera Patel', note.message)
        self.assertEqual(note.reference_id, self.profile_a.artist_id)
        self.submit(self.client_a)                                       # a double tap or a retry
        self.assertEqual(rows().count(), 1)

    def test_a_failure_in_the_notification_never_breaks_the_submission(self):
        from unittest.mock import patch
        with patch('sunndari_apps.artists.admin_notification.NotificationService.notify', side_effect=RuntimeError('down')):
            response = self.submit(self.client_a)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(ArtistProfile.objects.get(pk=self.profile_a.pk).submitted_for_review_at)

    def test_updating_the_profile_afterwards_adds_no_second_notification(self):
        self.submit(self.client_a)
        ArtistProfile.objects.filter(pk=self.profile_a.pk).update(bio='A new bio')
        self.assertEqual(rows().count(), 1)
