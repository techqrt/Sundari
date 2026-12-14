"""When an artist finishes onboarding and submits for review, the admin gets one SMS with the approved wording. Only the submission
sends it (not the steps before it), once per review round, never for an incomplete or repeated submission, and nothing that goes wrong with
the SMS can touch the submission. The HTTP boundary to the SMS gateway is replaced, so real request preparation is exercised but
nothing leaves the machine; these tests do not prove the live provider accepts this template."""
import json
import os
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests
from django.core.cache import cache
from django.test import TestCase

from sunndari.config import Configurations
from sunndari_apps.artists.admin_alert import AdminOnboardingAlert
from sunndari_apps.artists.models import ArtistProfile
from sunndari_apps.core.models.approval_status import ApprovalStatus
from tests.test_admin_panel import make_admin_client
from tests.test_artists import complete_onboarding_steps, make_authenticated_client
from tests.test_customers import seed_payment_statuses
from tests.test_sms_gateway import GATEWAY, OK_BODY, reply

SUBMIT = '/artists/onboarding/submit/'
REJECT = '/admin-panel/artists/reject/'
ADMIN_PHONE = '+91 98383 08712'
APPROVED_TEXT = ('Sunndari: Naye artist ne onboarding poori kar li hai. Artist: {name}, ID: {artist_id}. '
                 'Kripya admin panel mein review karke approve karein. - Sunndari')


class AlertFixture(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        seed_payment_statuses()
        for name in ('pending', 'approved', 'rejected'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name.title()})
        self.sms, self.gateway_body = [], OK_BODY
        self.transport_error = None
        for key, value in {**GATEWAY, 'admin_alert_phone': ADMIN_PHONE}.items():
            patcher = patch.object(Configurations, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (
            patch('requests.adapters.HTTPAdapter.send', lambda adapter, request, **kwargs: self._send(request)),
            patch('sunndari_apps.common.queueing.enqueue', side_effect=lambda task, *args: task.apply(args=args)),
            patch('sunndari_apps.notifications.utils.FirebaseUtils._ensure_initialized'),
            patch('sunndari_apps.notifications.utils.NotificationFirebaseUtils.sync_notification'),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.artist_client, self.artist_user = make_authenticated_client(phone_number='+919100095001')
        self.profile = complete_onboarding_steps(self.artist_client, self.artist_user, pay_fee=False)
        ArtistProfile.objects.filter(pk=self.profile.pk).update(display_name='Meera Patel')
        self.admin, _ = make_admin_client(phone_number='+919400095002')

    def _send(self, request):
        if self.transport_error:
            raise self.transport_error
        self.sms.append(parse_qs(urlsplit(request.url).query))
        return reply(request, body=self.gateway_body)

    def submit(self, commit=True):
        with self.captureOnCommitCallbacks(execute=commit):
            return self.artist_client.post(SUBMIT, {}, format='json')

    def texts(self):
        return [query['text'][0] for query in self.sms]

    def profile_row(self):
        return ArtistProfile.objects.select_related('approval_status').get(pk=self.profile.pk)


class AdminGetsOneSmsOnSubmissionTest(AlertFixture):

    def test_finishing_the_steps_sends_nothing_only_the_submission_does(self):
        self.assertEqual(self.sms, [])                                  # every step was completed in setUp, nothing was sent
        self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(len(self.sms), 1)

    def test_the_sms_has_the_approved_wording_with_the_artists_name_and_id_and_goes_to_the_admin_number(self):
        self.submit()
        query = self.sms[0]
        self.assertEqual(query['number'][0], '9838308712')
        self.assertEqual(query['text'][0], APPROVED_TEXT.format(name='Meera Patel', artist_id=self.profile.artist_id))

    def test_it_goes_out_through_the_same_sender_route_and_channel_as_the_otp(self):
        self.submit()
        query = self.sms[0]
        self.assertEqual((query['senderid'][0], query['route'][0], query['channel'][0]), (GATEWAY['sms_gateway_sender_id'], GATEWAY['sms_gateway_route'], 'Trans'))

    def test_the_sms_carries_no_phone_number_or_email_of_the_artist(self):
        self.submit()
        text = self.texts()[0]
        self.assertNotIn('9100095001', text)
        self.assertNotIn('@', text)

    def test_the_admin_number_is_only_in_configuration_never_in_the_code(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for folder in ('sunndari', 'sunndari_apps'):
            for here, _, names in os.walk(os.path.join(root, folder)):
                for name in names:
                    if name.endswith('.py'):
                        with open(os.path.join(here, name), encoding='utf-8') as handle:
                            self.assertNotIn('9838308712', handle.read(), os.path.join(here, name))


class NoSmsWhenItIsNotASubmissionTest(AlertFixture):

    def test_a_repeated_submission_does_not_send_a_second_sms(self):
        for _ in range(4):
            self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(len(self.sms), 1)

    def test_an_incomplete_application_cannot_submit_and_sends_nothing(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(terms_accepted_at=None)
        self.assertEqual(self.submit().status_code, 400)
        self.assertEqual(self.sms, [])
        self.assertIsNone(self.profile_row().submitted_for_review_at)

    def test_an_already_approved_artist_submitting_again_sends_nothing(self):
        self.submit()
        self.sms.clear()
        ArtistProfile.objects.filter(pk=self.profile.pk).update(approval_status=ApprovalStatus.objects.get(name='approved'))
        self.assertEqual(self.submit().status_code, 400)
        self.assertEqual(self.sms, [])

    def test_with_no_admin_number_configured_the_alert_is_off_and_the_submission_is_fine(self):
        with patch.object(Configurations, 'admin_alert_phone', ''):
            self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(self.sms, [])
        self.assertIsNotNone(self.profile_row().submitted_for_review_at)

    def test_it_is_not_sent_if_the_submission_is_rolled_back(self):
        self.submit(commit=False)                                       # on-commit work is thrown away, as when a submission fails
        self.assertEqual(self.sms, [])

    def test_an_artist_decided_on_before_the_job_runs_is_not_alerted_about(self):
        self.submit(commit=False)
        ArtistProfile.objects.filter(pk=self.profile.pk).update(approval_status=ApprovalStatus.objects.get(name='approved'))
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'not waiting for review')
        self.assertEqual(self.sms, [])


class OnePerReviewRoundTest(AlertFixture):

    def test_the_same_job_running_twice_sends_once(self):
        self.submit(commit=False)
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'sent')
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'already sent')
        self.assertEqual(len(self.sms), 1)

    def test_a_resubmission_after_a_rejection_is_a_new_round_and_alerts_again(self):
        self.submit()
        self.assertEqual(self.admin.put(REJECT, {'artist_id': self.profile.artist_id, 'reason': 'Blurry photos'}, format='json').status_code, 200)
        self.assertEqual(len(self.sms), 1)
        self.assertEqual(self.submit().status_code, 200)
        self.assertEqual(len(self.sms), 2)
        self.assertEqual(self.submit().status_code, 200)                # and a repeat of that one is quiet again
        self.assertEqual(len(self.sms), 2)


class SmsProblemsNeverTouchTheSubmissionTest(AlertFixture):

    def test_the_gateway_refusing_the_message_leaves_the_artist_submitted_and_is_retried_then_dropped(self):
        self.gateway_body = json.dumps({'ErrorCode': '006', 'ErrorMessage': 'Template mismatch'})
        resp = self.submit()
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(self.profile_row().submitted_for_review_at)
        self.assertEqual(self.profile_row().approval_status.name, 'pending')
        self.assertEqual(len(self.sms), 4)                              # the first try and 3 retries, then it is given up on, not raised

    def test_the_gateway_being_unreachable_leaves_the_artist_submitted(self):
        self.transport_error = requests.ConnectionError('gateway down')
        self.assertEqual(self.submit().status_code, 200)
        self.assertIsNotNone(self.profile_row().submitted_for_review_at)

    def test_a_failed_send_hands_the_claim_back_so_a_later_run_can_still_send_it(self):
        self.submit(commit=False)
        self.gateway_body = json.dumps({'ErrorCode': '006', 'ErrorMessage': 'refused'})
        from sunndari_apps.authentication.utils import SMSDeliveryError
        with self.assertRaises(SMSDeliveryError):
            AdminOnboardingAlert.deliver(self.profile.artist_id)
        self.gateway_body = OK_BODY
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'sent')
        self.assertEqual(AdminOnboardingAlert.deliver(self.profile.artist_id), 'already sent')

    def test_the_gateway_password_is_never_in_what_is_logged(self):
        self.gateway_body = json.dumps({'ErrorCode': '006', 'ErrorMessage': 'refused'})
        with self.assertLogs(level='WARNING') as logs:
            self.submit()
        self.assertNotIn(GATEWAY['sms_gateway_password'], '\n'.join(logs.output))


class NameInTheSmsTest(AlertFixture):

    def name_sent(self, display_name):
        self.submit(commit=False)                                       # the artist is waiting for review; the job is run by hand below
        ArtistProfile.objects.filter(pk=self.profile.pk).update(display_name=display_name)
        self.sms.clear()
        cache.clear()
        AdminOnboardingAlert.deliver(self.profile.artist_id)
        return self.texts()[0]

    def test_a_long_name_is_cut_and_odd_characters_are_dropped(self):
        text = self.name_sent('<b>Meera</b> {artist_id} & Co ' + 'x' * 80)
        name = text.split('Artist: ')[1].split(', ID:')[0]
        self.assertLessEqual(len(name), 30)
        for odd in ('<', '>', '{', '}', '&'):
            self.assertNotIn(odd, name)

    def test_a_name_with_only_symbols_falls_back_to_artist(self):
        self.assertIn('Artist: Artist, ID:', self.name_sent('<<<>>>'))

    def test_a_name_in_hindi_or_gujarati_falls_back_to_artist_because_the_sms_is_plain_text(self):
        for name in ('मीरा पटेल', 'મીરા પટેલ'):
            self.assertIn('Artist: Artist, ID:', self.name_sent(name))

    def test_accents_are_reduced_to_plain_letters(self):
        self.assertIn('Artist: Zoe Muller, ID:', self.name_sent('Zoë Müller'))
