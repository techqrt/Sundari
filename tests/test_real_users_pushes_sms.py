"""How real users and operators break the pushes and the admin onboarding SMS. Existing suites cover the happy paths, token failures,
repeats and the gateway being down; these are the other ways in: a phone shared by two accounts, a deactivated customer, a
mistyped SMS template in the server settings, hostile text in an artist's name, and two artists submitting at once."""
from unittest.mock import patch

from django.core.cache import cache

from sunndari.config import Configurations
from sunndari_apps.artists.admin_alert import AdminOnboardingAlert
from sunndari_apps.artists.models import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.notifications.models.notification import Notification
from tests.test_admin_onboarding_alert import ADMIN_PHONE, APPROVED_TEXT, AlertFixture
from tests.test_artists import complete_onboarding_steps, make_authenticated_client
from tests.test_booking_accept_push import CUSTOMER_TOKEN, STATUS, PushFixture

PROFILE_UPDATE = '/users/profile/update/'


class Way1ASharedPhoneTest(PushFixture):
    """Two accounts use one phone. The second one registers the device token through the profile update, as the app does after a
    token refresh. The first one must stop receiving pushes on that phone."""

    def test_registering_a_token_through_the_profile_update_takes_it_from_its_previous_owner(self):
        resp = self.artist_client.put(PROFILE_UPDATE, {'fcm_token': CUSTOMER_TOKEN}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        holders = list(User.objects.filter(fcm_token=CUSTOMER_TOKEN).values_list('user_id', flat=True))
        self.assertEqual(holders, [self.artist_user.user_id])

    def test_after_the_device_moved_the_old_owners_booking_push_goes_nowhere_and_the_new_owner_gets_nothing_of_it(self):
        booking_id = self.booking()
        self.artist_client.put(PROFILE_UPDATE, {'fcm_token': CUSTOMER_TOKEN}, format='json')
        self.assertEqual(self.artist_client.put(STATUS, {'booking_id': booking_id, 'status': 'confirmed'}, format='json').status_code, 200)
        self.assertEqual([m.token for m in self.sent], [])                                        # the customer no longer has a device on file
        self.assertTrue(Notification.objects.filter(user_id=self.customer_user.user_id, type='booking_confirmed').exists())   # the bell still has it


class Way2ADeactivatedCustomerTest(PushFixture):

    def test_a_customer_who_left_is_not_pushed_even_if_a_token_is_still_on_file(self):
        booking_id = self.booking()
        User.objects.filter(pk=self.customer_user.pk).update(is_active=False, fcm_token=CUSTOMER_TOKEN)
        resp = self.artist_client.put(STATUS, {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        self.assertIn(resp.status_code, (200, 400))
        self.assertEqual(self.sent, [])


class Way3BlankDeviceTokensTest(PushFixture):

    def test_a_blank_or_spaces_only_token_is_never_sent_to_firebase_and_never_fails_the_acceptance(self):
        for blank in ('', '   ', '\n'):
            booking_id = self.booking(hour=9 + len(blank))
            User.objects.filter(pk=self.customer_user.pk).update(fcm_token=blank)
            resp = self.artist_client.put(STATUS, {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
            self.assertEqual(resp.status_code, 200, (blank, resp.content))
            self.assertEqual(self.sent, [], repr(blank))


class Way4AMistypedTemplateTest(AlertFixture):
    """An operator edits SMS_ADMIN_ONBOARDING_TEMPLATE on the server and gets a brace wrong. The artist's submission must still work and
    the admin must still be told, with the approved wording, rather than the alert being lost."""

    def run_with_template(self, template):
        with patch.object(Configurations, 'sms_admin_onboarding_template', template):
            resp = self.submit()
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp

    def test_an_unknown_placeholder_or_a_stray_brace_still_alerts_with_the_approved_wording(self):
        for number, template in enumerate(('Hi {artist_name} id {artist_id}', 'Naya artist {name', 'Artist }{ {0}', '', '   ')):
            cache.clear()
            ArtistProfile.objects.filter(pk=self.profile.pk).update(submitted_for_review_at=None)
            self.sms.clear()
            self.run_with_template(template)
            self.assertEqual(self.texts(), [APPROVED_TEXT.format(name='Meera Patel', artist_id=self.profile.artist_id)], repr(template))


class Way5HostileNamesAndNumbersTest(AlertFixture):

    def sms_for(self, name):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(display_name=name)
        self.assertEqual(self.submit().status_code, 200)
        return self.texts()[-1]

    def test_braces_percent_newlines_links_and_huge_names_cannot_change_or_break_the_message(self):
        for name in ('{artist_id}', '{0}', '%s %d', 'Meera\r\nBcc: x@evil.com', 'a' * 5000, '<script>alert(1)</script>', 'Robert"); DROP TABLE', '😀😀'):
            cache.clear()
            ArtistProfile.objects.filter(pk=self.profile.pk).update(submitted_for_review_at=None)
            text = self.sms_for(name)
            self.assertTrue(text.startswith('Sunndari: Naye artist ne onboarding poori kar li hai. Artist: '), name)
            self.assertTrue(text.endswith(f', ID: {self.profile.artist_id}. Kripya admin panel mein review karke approve karein. - Sunndari'), name)
            self.assertNotIn('\n', text)
            self.assertNotIn('@', text)
            self.assertLessEqual(len(text), 200, name)

    def test_two_artists_waiting_at_once_each_get_their_own_alert_with_their_own_id(self):
        from django.utils import timezone
        from tests.test_customers import make_artist
        _, _, other = make_artist(phone_number='+919100095077')
        pending = self.profile.approval_status
        ArtistProfile.objects.filter(pk=other.pk).update(display_name='Second Artist', submitted_for_review_at=timezone.now(), approval_status=pending)
        ArtistProfile.objects.filter(pk=self.profile.pk).update(submitted_for_review_at=timezone.now(), approval_status=pending)
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'sent')
        self.assertEqual(AdminOnboardingAlert.deliver(other.artist_id), 'sent')                 # the first one's claim does not block the second
        self.assertEqual(AdminOnboardingAlert.deliver(other.artist_id), 'already sent')
        texts = self.texts()
        self.assertIn(f'Artist: Meera Patel, ID: {self.profile.artist_id}.', texts[0])
        self.assertIn(f'Artist: Second Artist, ID: {other.artist_id}.', texts[1])

    def test_odd_admin_number_formats_are_sent_as_the_plain_ten_digits_and_junk_never_breaks_the_submission(self):
        for configured, expected in (('9838308712', '9838308712'), ('+91-98383-08712', '9838308712'), ('919838308712', '9838308712')):
            cache.clear()
            ArtistProfile.objects.filter(pk=self.profile.pk).update(submitted_for_review_at=None)
            self.sms.clear()
            with patch.object(Configurations, 'admin_alert_phone', configured):
                self.assertEqual(self.submit().status_code, 200)
            self.assertEqual([q['number'][0] for q in self.sms], [expected], configured)
        cache.clear()
        ArtistProfile.objects.filter(pk=self.profile.pk).update(submitted_for_review_at=None)
        with patch.object(Configurations, 'admin_alert_phone', 'not-a-number'):
            self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(ArtistProfile.objects.get(pk=self.profile.pk).approval_status.name, 'pending')
