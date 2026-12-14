"""When an admin approves an artist, the artist's own device gets a real Firebase push: `type=artist_approved`, `artist_id` and
`role=artist`. Once, only after the approval really happened, never for a rejection, a repeat, a failed attempt or another person's
device, and the approval never depends on the push. Both ways to approve are covered: the admin panel API and the status field in Django
admin. Firebase itself is replaced (it is switched off under the test runner); everything else is the real code."""
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.test import RequestFactory, TestCase
from firebase_admin import messaging

from sunndari_apps.artists.admin import ArtistProfileAdmin
from sunndari_apps.artists.models import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.notifications.models.notification import Notification
from tests.test_admin_panel import make_admin_client, verify_id_proof
from tests.test_artists import complete_onboarding_steps, make_authenticated_client
from tests.test_customers import make_customer, seed_payment_statuses

SUBMIT = '/artists/onboarding/submit/'
APPROVE = '/admin-panel/artists/approve/'
REJECT = '/admin-panel/artists/reject/'
ARTIST_TOKEN, CUSTOMER_TOKEN, ADMIN_TOKEN = 'token-artist', 'token-customer', 'token-admin'


class ApprovalFixture(TestCase):

    def setUp(self):
        seed_payment_statuses()
        for name in ('pending', 'approved', 'rejected', 'suspended'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name.title()})
        self.artist_client, self.artist_user = make_authenticated_client(phone_number='+919100090001')
        self.profile = complete_onboarding_steps(self.artist_client, self.artist_user, pay_fee=False)
        self.admin, self.admin_user = make_admin_client(phone_number='+919400090002')
        _, self.customer_user = make_customer(phone_number='+919900090003')
        User.objects.filter(pk=self.artist_user.pk).update(fcm_token=ARTIST_TOKEN)
        User.objects.filter(pk=self.customer_user.pk).update(fcm_token=CUSTOMER_TOKEN)
        User.objects.filter(pk=self.admin_user.pk).update(fcm_token=ADMIN_TOKEN)
        self.sent, self.send_error = [], None
        patchers = (
            patch('sunndari_apps.notifications.utils.FirebaseUtils._ensure_initialized'),
            patch('sunndari_apps.notifications.utils.messaging.send', side_effect=self._fake_send),
            patch('sunndari_apps.notifications.utils.NotificationFirebaseUtils.sync_notification'),
        )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fake_send(self, message):
        if self.send_error:
            raise self.send_error
        self.sent.append(message)
        return f'projects/test/messages/{len(self.sent)}'

    def submit(self):
        self.assertEqual(self.artist_client.post(SUBMIT, {}, format='json').status_code, 200)
        self.sent.clear()

    def submit_and_verify_kyc(self):
        self.submit()
        verify_id_proof(self.admin, self.profile)
        self.sent.clear()

    def approve(self, client=None):
        return (client or self.admin).put(APPROVE, {'artist_id': self.profile.artist_id}, format='json')

    def approval_pushes(self):
        return [m for m in self.sent if m.data.get('type') == 'artist_approved']

    def status(self):
        return ArtistProfile.objects.select_related('approval_status').get(pk=self.profile.pk).approval_status.name


class ArtistGetsARealPushOnApprovalTest(ApprovalFixture):

    def test_approving_sends_one_push_with_the_agreed_payload_to_the_artists_device(self):
        self.submit_and_verify_kyc()
        self.assertEqual(self.approve().status_code, 200)
        pushes = self.approval_pushes()
        self.assertEqual(len(pushes), 1)
        push = pushes[0]
        self.assertEqual(push.token, ARTIST_TOKEN)
        self.assertEqual((push.data['type'], push.data['artist_id'], push.data['role']), ('artist_approved', str(self.profile.artist_id), 'artist'))
        self.assertEqual(push.data['referenceId'], str(self.profile.artist_id))
        self.assertEqual(push.notification.title, 'Profile approved')

    def test_the_notification_row_records_that_firebase_accepted_it(self):
        self.submit_and_verify_kyc()
        self.approve()
        row = Notification.objects.get(user=self.artist_user, type='artist_approved')
        self.assertEqual((row.delivery_status, row.fcm_message_id, row.reference_id), ('sent', 'projects/test/messages/1', self.profile.artist_id))

    def test_nobody_else_is_pushed_not_a_customer_and_not_the_admin(self):
        self.submit_and_verify_kyc()
        self.approve()
        self.assertEqual({m.token for m in self.sent}, {ARTIST_TOKEN})
        self.assertFalse(Notification.objects.filter(user__in=[self.customer_user, self.admin_user], type='artist_approved').exists())

    def test_the_words_say_what_the_artist_can_do_next(self):
        self.submit_and_verify_kyc()
        self.approve()
        self.assertIn('Complete your registration payment', self.approval_pushes()[0].notification.body)       # fee unpaid: not bookable yet

    def test_a_fee_exempt_artist_is_told_they_can_receive_bookings(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(registration_fee_exempt=True)
        self.submit_and_verify_kyc()
        self.approve()
        self.assertIn('You can now receive bookings', self.approval_pushes()[0].notification.body)


class NoPushWhenApprovalDidNotHappenTest(ApprovalFixture):

    def test_a_repeated_approval_is_a_no_op_and_pushes_only_once(self):
        self.submit_and_verify_kyc()
        self.assertEqual(self.approve().status_code, 200)
        for _ in range(3):
            self.assertEqual(self.approve().status_code, 200)
        self.assertEqual(len(self.approval_pushes()), 1)
        self.assertEqual(Notification.objects.filter(user=self.artist_user, type='artist_approved').count(), 1)

    def test_approval_without_a_verified_id_proof_fails_and_sends_nothing(self):
        self.submit()
        self.assertEqual(self.approve().status_code, 400)
        self.assertEqual(self.approval_pushes(), [])
        self.assertEqual(self.status(), 'pending')

    def test_an_artist_who_never_submitted_cannot_be_approved_and_gets_nothing(self):
        self.assertEqual(self.approve().status_code, 400)
        self.assertEqual(self.sent, [])

    def test_an_artist_cannot_approve_themselves(self):
        self.submit_and_verify_kyc()
        self.assertGreaterEqual(self.approve(client=self.artist_client).status_code, 400)
        self.assertEqual(self.approval_pushes(), [])
        self.assertEqual(self.status(), 'pending')

    def test_an_unknown_artist_sends_nothing(self):
        resp = self.admin.put(APPROVE, {'artist_id': 999999}, format='json')
        self.assertGreaterEqual(resp.status_code, 400)
        self.assertEqual(self.sent, [])

    def test_a_rejection_does_not_send_the_approval_push(self):
        self.submit()
        self.assertEqual(self.admin.put(REJECT, {'artist_id': self.profile.artist_id, 'reason': 'Blurry photos'}, format='json').status_code, 200)
        self.assertEqual(self.approval_pushes(), [])
        self.assertFalse(Notification.objects.filter(type='artist_approved').exists())
        self.assertEqual(self.status(), 'rejected')


class BadDevicesNeverBlockApprovalTest(ApprovalFixture):

    def test_an_artist_with_no_token_is_still_approved_and_the_failure_is_recorded(self):
        User.objects.filter(pk=self.artist_user.pk).update(fcm_token=None)
        self.submit_and_verify_kyc()
        self.assertEqual(self.approve().status_code, 200)
        self.assertEqual(self.status(), 'approved')
        row = Notification.objects.get(user=self.artist_user, type='artist_approved')
        self.assertEqual(row.delivery_status, 'failed')
        self.assertIn('No device token', row.failure_reason)

    def test_an_expired_token_is_cleared_and_the_approval_still_stands(self):
        self.submit_and_verify_kyc()
        self.send_error = messaging.UnregisteredError('token expired')
        self.assertEqual(self.approve().status_code, 200)
        self.artist_user.refresh_from_db()
        self.assertIsNone(self.artist_user.fcm_token)
        self.assertEqual(self.status(), 'approved')

    def test_firebase_being_down_never_fails_the_approval(self):
        self.submit_and_verify_kyc()
        self.send_error = RuntimeError('FCM unavailable')
        self.assertEqual(self.approve().status_code, 200)
        self.assertEqual(self.status(), 'approved')
        self.assertEqual(Notification.objects.get(user=self.artist_user, type='artist_approved').delivery_status, 'failed')


class ApprovingInDjangoAdminTest(ApprovalFixture):
    """The status field of an artist profile can also be changed in Django admin. Approving there is an approval too."""

    class FakeForm:
        def __init__(self, *changed):
            self.changed_data = list(changed)

    def save_in_admin(self, approval_name=None, changed=('approval_status',)):
        profile = ArtistProfile.objects.get(pk=self.profile.pk)
        if approval_name:
            profile.approval_status = ApprovalStatus.objects.get(name=approval_name)
        request = RequestFactory().post('/admin/')
        request.user = self.admin_user
        ArtistProfileAdmin(ArtistProfile, site).save_model(request, profile, self.FakeForm(*changed), change=True)

    def test_changing_the_status_to_approved_pushes_the_artist_once(self):
        self.save_in_admin('approved')
        self.assertEqual(self.status(), 'approved')
        pushes = self.approval_pushes()
        self.assertEqual(len(pushes), 1)
        self.assertEqual((pushes[0].token, pushes[0].data['artist_id'], pushes[0].data['role']), (ARTIST_TOKEN, str(self.profile.artist_id), 'artist'))

    def test_saving_an_already_approved_profile_again_says_nothing(self):
        self.save_in_admin('approved')
        self.sent.clear()
        self.save_in_admin(None, changed=('city',))
        self.assertEqual(self.sent, [])
        self.assertEqual(Notification.objects.filter(type='artist_approved').count(), 1)

    def test_other_status_changes_and_other_edits_say_nothing(self):
        self.save_in_admin('rejected')
        self.save_in_admin('pending')
        self.save_in_admin(None, changed=('bio',))
        self.assertEqual(self.sent, [])

    def test_a_new_profile_created_in_admin_says_nothing(self):
        profile = ArtistProfile.objects.get(pk=self.profile.pk)
        profile.approval_status = ApprovalStatus.objects.get(name='approved')
        request = RequestFactory().post('/admin/')
        request.user = self.admin_user
        ArtistProfileAdmin(ArtistProfile, site).save_model(request, profile, self.FakeForm('approval_status'), change=False)
        self.assertEqual(self.sent, [])
