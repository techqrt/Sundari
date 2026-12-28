"""Centralized Approval Management, step 2 (artist onboarding): Approve and Reject on the page run the existing admin-app approval code, so the
result is the same as deciding through the admin API: the KYC rule, the review history row, the notification, the registration fee refund.
Each test that compares the two ways decides one artist on the page and a twin through the API."""
from unittest.mock import MagicMock, patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, ArtistRegistrationPayment, ArtistReviewFeedback
from sunndari_apps.artists.registration_payment_service import RegistrationPaymentService
from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.core.models import LocationType, ServiceCategory, ServiceSubCategory
from sunndari_apps.notifications.models.notification import Notification
from tests.test_admin_panel import make_admin_client, verify_id_proof
from tests.test_artists import complete_onboarding_steps, make_authenticated_client
from tests.test_customers import seed_payment_statuses

SUBMIT = '/artists/onboarding/submit/'
API_APPROVE = '/admin-panel/artists/approve/'
API_REJECT = '/admin-panel/artists/reject/'
INITIATE = '/artists/registration/payment/initiate/'
GATEWAY = 'sunndari_apps.artists.registration_payment_service.RazorpayGateway.get_client'
PAGE = '/admin/approvals/'
DECISION_NOTICES = ('artist_approved', 'artist_rejected', 'refund_initiated')


def _category(name='Hair'):
    return ServiceCategory.objects.get_or_create(name=name)[0]


def _sub_category(category=None, name='Haircut'):
    return ServiceSubCategory.objects.get_or_create(category=category or _category(), name=name)[0]


def _location_type(name='Home Visit'):
    return LocationType.objects.get_or_create(name=name)[0]


class Base(TestCase):
    def setUp(self):
        seed_payment_statuses()
        for name in ('pending', 'approved', 'rejected', 'suspended'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name.title()})
        self.gateway = MagicMock()
        self.gateway.order.create.side_effect = lambda data: {'id': f"order_{data['receipt']}"}
        self.gateway.payment.refund.return_value = {'id': 'rfnd_1'}
        for patcher in (patch(GATEWAY, return_value=self.gateway),
                        patch('sunndari_apps.notifications.utils.NotificationFirebaseUtils.sync_notification')):   # Firebase is off under tests
            patcher.start()
            self.addCleanup(patcher.stop)
        self.api_admin, self.app_admin = make_admin_client(phone_number='+919400000801')
        User.objects.filter(pk=self.app_admin.pk).update(email='asha@sundari.test')
        self.staff = get_user_model().objects.create_superuser(username='asha', email='asha@sundari.test', password='x')
        self.client.force_login(self.staff)
        self.n = 0

    def pending_artist(self, kyc=True):
        """An artist who completed onboarding through the real endpoints and sent it for review."""
        self.n += 1
        client, user = make_authenticated_client(phone_number=f'+91910000{self.n:04d}')
        # The onboarding helper creates its category afresh each time; here several artists share one, so it must reuse it.
        with patch('tests.test_artists.make_category', _category), patch('tests.test_artists.make_sub_category', _sub_category), \
                patch('tests.test_artists.make_location_type', _location_type):
            profile = complete_onboarding_steps(client, user, pay_fee=False)
        if kyc:
            verify_id_proof(self.api_admin, profile)
        self.assertEqual(client.post(SUBMIT, {}, format='json').status_code, 200)
        profile.refresh_from_db()
        return client, user, profile

    def act(self, profile, action, note=None, **extra):
        data = {'page': 1, **({'note': note} if note is not None else {})}
        return self.client.post(reverse('admin_approvals_decide', args=['artist', profile.artist_id, action]), data, **extra)

    def state(self, profile):
        profile = ArtistProfile.objects.select_related('approval_status').get(pk=profile.pk)
        feedback = list(ArtistReviewFeedback.objects.filter(artist_id=profile.artist_id).values_list('decision', 'message', 'admin_user_id'))
        notes = sorted(Notification.objects.filter(user_id=profile.user_id, type__in=DECISION_NOTICES).values_list('type', 'title', 'message'))
        return {'status': profile.approval_status.name, 'reason': profile.rejection_reason, 'accepting': profile.is_accepting_bookings,
                'submitted': profile.submitted_for_review_at is not None, 'feedback': feedback, 'notes': notes}

    def messages(self, resp):
        return [str(m) for m in resp.wsgi_request._messages]

    def pending_ids(self):
        return [r.record_id for r in self.client.get(PAGE).context['rows'] if r.type_key == 'artist']


class ApproveTest(Base):
    def test_approving_on_the_page_gives_the_same_result_as_the_admin_api(self):
        _, _, on_page = self.pending_artist()
        _, _, via_api = self.pending_artist()
        resp = self.act(on_page, 'approve')
        self.assertEqual(self.api_admin.put(API_APPROVE, {'artist_id': via_api.artist_id}, format='json').status_code, 200)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.state(on_page), self.state(via_api))
        self.assertEqual(self.state(on_page)['status'], 'approved')

    def test_the_artist_gets_one_approval_notice_and_the_review_history_names_the_acting_admin(self):
        _, _, profile = self.pending_artist()
        self.act(profile, 'approve')
        state = self.state(profile)
        self.assertEqual([n[0] for n in state['notes']], ['artist_approved'])
        self.assertEqual(state['feedback'], [('approved', '', self.app_admin.user_id)])

    def test_an_approved_artist_leaves_the_list_and_the_page_confirms(self):
        _, _, profile = self.pending_artist()
        resp = self.act(profile, 'approve')
        self.assertNotIn(profile.artist_id, self.pending_ids())
        self.assertIn(f'Artist onboarding #{profile.artist_id} approved.', self.messages(resp))

    def test_without_a_verified_id_proof_the_existing_rule_refuses_and_nothing_changes(self):
        _, _, profile = self.pending_artist(kyc=False)
        before = self.state(profile)
        resp = self.act(profile, 'approve')
        self.assertEqual(self.state(profile), before)
        self.assertTrue(any(Constants.kyc_not_verified in m for m in self.messages(resp)))
        self.assertIn(profile.artist_id, self.pending_ids())

    def test_a_second_approval_changes_nothing_and_adds_no_second_notice(self):
        _, _, profile = self.pending_artist()
        self.act(profile, 'approve')
        after_first = self.state(profile)
        resp = self.act(profile, 'approve')
        self.assertEqual(self.state(profile), after_first)
        self.assertEqual(len(after_first['feedback']), 1)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_only_the_chosen_artist_is_decided(self):
        _, _, one = self.pending_artist()
        _, _, other = self.pending_artist()
        self.act(one, 'approve')
        self.assertEqual((self.state(one)['status'], self.state(other)['status']), ('approved', 'pending'))

    def test_the_decision_is_written_to_the_admin_history_under_the_staff_member(self):
        _, _, profile = self.pending_artist()
        self.act(profile, 'approve')
        entry = LogEntry.objects.get(object_id=str(profile.artist_id), content_type__model='artistprofile')
        self.assertEqual(entry.user_id, self.staff.pk)
        self.assertIn('approved', entry.change_message)


class RejectTest(Base):
    def test_rejecting_on_the_page_gives_the_same_result_as_the_admin_api(self):
        _, _, on_page = self.pending_artist()
        _, _, via_api = self.pending_artist()
        self.act(on_page, 'reject', note='Photos unclear')
        self.assertEqual(self.api_admin.put(API_REJECT, {'artist_id': via_api.artist_id, 'reason': 'Photos unclear'}, format='json').status_code, 200)
        self.assertEqual(self.state(on_page), self.state(via_api))
        state = self.state(on_page)
        self.assertEqual((state['status'], state['reason'], state['accepting'], state['submitted']), ('rejected', 'Photos unclear', False, False))
        self.assertEqual([n[0] for n in state['notes']], ['artist_rejected'])
        self.assertEqual(state['notes'][0][2], 'Photos unclear')

    def test_a_rejection_without_a_reason_is_allowed_like_the_api_and_uses_the_standard_text(self):
        _, _, profile = self.pending_artist()
        self.act(profile, 'reject')
        self.assertEqual(self.state(profile)['status'], 'rejected')
        self.assertIn('needs changes', self.state(profile)['notes'][0][2])

    def test_a_rejected_artist_leaves_the_list(self):
        _, _, profile = self.pending_artist()
        self.act(profile, 'reject', note='x')
        self.assertNotIn(profile.artist_id, self.pending_ids())

    def test_rejecting_returns_the_registration_fee_through_the_gateway_once(self):
        client, _, profile = self.pending_artist()
        resp = client.post(INITIATE, {}, format='json')
        payment = ArtistRegistrationPayment.objects.get(gateway_order_id=resp.data['data']['gateway_order_id'])
        self.assertEqual(RegistrationPaymentService.settle(payment.pk, 'pay_1'), 'applied')
        self.act(profile, 'reject', note='Re-check')
        self.gateway.payment.refund.assert_called_once()
        payment.refresh_from_db()
        self.assertEqual((payment.status.name, payment.gateway_refund_id), ('refunded', 'rfnd_1'))
        self.act(profile, 'reject', note='Re-check')                       # a repeat on the page: not pending any more
        self.gateway.payment.refund.assert_called_once()

    def test_an_artist_approved_in_the_meantime_cannot_be_rejected_from_a_stale_page(self):
        _, _, profile = self.pending_artist()
        self.api_admin.put(API_APPROVE, {'artist_id': profile.artist_id}, format='json')
        before = self.state(profile)
        resp = self.act(profile, 'reject', note='late')
        self.assertEqual(self.state(profile), before)
        self.assertEqual(self.state(profile)['status'], 'approved')
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))


class SafetyTest(Base):
    def test_a_get_cannot_decide(self):
        _, _, profile = self.pending_artist()
        before = self.state(profile)
        resp = self.client.get(reverse('admin_approvals_decide', args=['artist', profile.artist_id, 'approve']))
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(self.state(profile), before)

    def test_a_post_without_the_csrf_token_is_refused(self):
        _, _, profile = self.pending_artist()
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        before = self.state(profile)
        resp = strict.post(reverse('admin_approvals_decide', args=['artist', profile.artist_id, 'approve']), {})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.state(profile), before)

    def test_anonymous_and_non_staff_visitors_cannot_decide(self):
        _, _, profile = self.pending_artist()
        before = self.state(profile)
        self.client.logout()
        resp = self.act(profile, 'approve')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/admin/login/', resp['Location'])                  # sent to log in, not just refused
        self.client.force_login(get_user_model().objects.create_user(username='plain', password='x'))
        resp = self.act(profile, 'approve')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/admin/login/', resp['Location'])
        self.assertEqual(self.state(profile), before)

    def test_staff_who_may_only_view_cannot_decide_and_see_no_buttons(self):
        _, _, profile = self.pending_artist()
        viewer = get_user_model().objects.create_user(username='viewer', email='asha@sundari.test', password='x', is_staff=True)
        viewer.user_permissions.add(*Permission.objects.filter(codename__in=['view_artistprofile']))
        self.client.force_login(viewer)
        before = self.state(profile)
        resp = self.act(profile, 'approve')
        self.assertEqual(self.state(profile), before)
        self.assertTrue(any('permission' in m for m in self.messages(resp)))
        page = self.client.get(PAGE)
        self.assertNotContains(page, 'Approve</button>')

    def test_a_staff_account_that_matches_no_admin_decides_nothing_when_there_are_several_admins(self):
        _, _, profile = self.pending_artist()
        make_admin_client(phone_number='+919400000802')                       # a second admin: no single fallback any more
        stranger = get_user_model().objects.create_superuser(username='stranger', email='nobody@sundari.test', password='x')
        self.client.force_login(stranger)
        before = self.state(profile)
        resp = self.act(profile, 'approve')
        self.assertEqual(self.state(profile), before)
        self.assertTrue(any('could not be matched' in m for m in self.messages(resp)))

    def test_an_unknown_record_is_reported_not_a_crash(self):
        resp = self.client.post(reverse('admin_approvals_decide', args=['artist', 999999, 'approve']), {})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(any('not waiting for approval' in m for m in self.messages(resp)))

    def test_unknown_actions_and_types_are_not_found(self):
        for args in (['artist', 1, 'delete'], ['portfolio', 1, 'remove'], ['nope', 1, 'approve']):
            self.assertEqual(self.client.post(reverse('admin_approvals_decide', args=args), {}).status_code, 404, args)


class PageTest(Base):
    def test_the_original_screens_and_their_approval_still_work(self):
        _, _, profile = self.pending_artist()
        self.assertEqual(self.client.get(reverse('admin:artists_artistprofile_changelist')).status_code, 200)
        self.assertEqual(self.client.get(reverse('admin:artists_artistprofile_change', args=[profile.pk])).status_code, 200)
        self.assertEqual(self.api_admin.put(API_APPROVE, {'artist_id': profile.artist_id}, format='json').status_code, 200)
