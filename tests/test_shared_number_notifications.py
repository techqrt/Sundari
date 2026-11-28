"""T5 of the shared-number work: with one phone number holding an Artist and a Customer account, notifications are still
delivered by ACCOUNT, never by number. Every channel (the saved notification, the Firestore feed, the push to the device token,
the email copy) is keyed by the account, and each account's device token is its own: signing in, refreshing, clearing or losing
the token in one role never changes the other. No production code changed for this task; these tests pin the behaviour.

Two limits are pinned on purpose: an account holds ONE device token (the latest sign-in wins, as before), and a token that two
accounts register is owned by the last one to sign in (see test_a_token_both_apps_register_belongs_to_the_last_sign_in)."""
from unittest.mock import MagicMock, patch

from django.test import TestCase
from firebase_admin import messaging
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari_apps.authentication.models import User
from sunndari_apps.authentication.utils import generate_refresh_token
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.notifications.tasks import send_notification_email
from sunndari_apps.notifications.utils import NotificationEmailChannel, NotificationGateway, NotificationService
from tests.test_failure_modes import GatewayFixture

SHARED = '+919876543210'
ARTIST_DEVICE = 'device-token-artist-app'
CUSTOMER_DEVICE = 'device-token-customer-app'
UTILS = 'sunndari_apps.notifications.utils'


def token_of(user_id):
    return User.objects.get(user_id=user_id).fcm_token


class SharedNumberDeliveryTest(GatewayFixture, TestCase):
    """The artist and the customer of a real booking, now registered on the same number, each with their own app's token."""

    def setUp(self):
        super().setUp()
        self.artist_uid, self.customer_uid = self.profile.user_id, self.customer.user_id
        User.objects.filter(user_id=self.artist_uid).update(phone_number=SHARED, fcm_token=ARTIST_DEVICE, email='artist@example.com')
        User.objects.filter(user_id=self.customer_uid).update(phone_number=SHARED, fcm_token=CUSTOMER_DEVICE, email='customer@example.com')
        self.pushes = []                                                   # (token, notificationId, type)
        self.feed = []                                                     # user_id of each Firestore feed write
        for target, kwargs in (
            (f'{UTILS}.FirebaseUtils._ensure_initialized', {}),
            (f'{UTILS}.messaging.send', {'side_effect': self.record_push}),
            (f'{UTILS}.NotificationFirebaseUtils.sync_notification', {'side_effect': self.record_feed}),
        ):
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record_push(self, message):
        data = message.data or {}                                          # a direct gateway call carries no payload
        self.pushes.append((message.token, int(data.get('notificationId', 0)), data.get('type', '')))
        return f'msg-{len(self.pushes)}'

    def record_feed(self, **kwargs):
        self.feed.append(kwargs['user_id'])

    # ── real booking events ──────────────────────────────────────────────────────────────────────
    def test_a_payment_notifies_each_account_on_its_own_device_only(self):
        self._pay()
        rows = {n.notification_id: n for n in Notification.objects.all()}
        by_user = {uid: [n for n in rows.values() if n.user_id == uid] for uid in (self.artist_uid, self.customer_uid)}
        self.assertTrue(by_user[self.artist_uid], 'the artist heard about the paid booking')
        self.assertTrue(by_user[self.customer_uid], 'the customer got the payment notice')
        self.assertEqual(set(rows), {nid for _, nid, _ in self.pushes})
        expected_device = {self.artist_uid: ARTIST_DEVICE, self.customer_uid: CUSTOMER_DEVICE}
        for token, notification_id, _ in self.pushes:
            self.assertEqual(token, expected_device[rows[notification_id].user_id], f'notification {notification_id}')
        self.assertTrue(all(n.delivery_status == 'sent' for n in rows.values()))

    def test_the_feed_is_written_under_each_accounts_own_id_not_the_number(self):
        self._pay()
        self.assertEqual(set(self.feed), {self.artist_uid, self.customer_uid})
        self.assertEqual(sorted(self.feed), sorted(Notification.objects.values_list('user_id', flat=True)))

    def test_an_artist_notice_never_reaches_the_customer_and_the_other_way_round(self):
        NotificationService.notify(self.artist_uid, 'For the artist', 'x', type='new_booking_alert')
        NotificationService.notify(self.customer_uid, 'For the customer', 'x', type='booking_confirmed')
        self.assertEqual([t for t, _, kind in self.pushes if kind == 'new_booking_alert'], [ARTIST_DEVICE])
        self.assertEqual([t for t, _, kind in self.pushes if kind == 'booking_confirmed'], [CUSTOMER_DEVICE])
        self.assertEqual(Notification.objects.filter(user_id=self.artist_uid).count(), 1)
        self.assertEqual(Notification.objects.filter(user_id=self.customer_uid).count(), 1)
        self.assertEqual(Notification.objects.get(user_id=self.artist_uid).title, 'For the artist')

    def test_the_email_copy_goes_to_the_accounts_own_address(self):
        sent_to = []
        with patch.object(Configurations, 'email_notifications_enabled', True), \
                patch('sunndari_apps.notifications.tasks.send_email', side_effect=lambda **kw: sent_to.append(kw['to'])):
            ids = {uid: NotificationService.notify(uid, 'Hello', 'there', type='booking_confirmed')
                   for uid in (self.artist_uid, self.customer_uid)}
            for uid in ids:
                self.assertTrue(NotificationEmailChannel.wants_email('booking_confirmed', uid))
            send_notification_email(ids[self.artist_uid])
            send_notification_email(ids[self.customer_uid])
        self.assertEqual(sent_to, ['artist@example.com', 'customer@example.com'])

    # ── a token that stops working, an account that leaves ───────────────────────────────────────
    def test_a_dead_artist_token_is_dropped_without_touching_the_customers(self):
        def reject_the_artists_device(message):
            if message.token == ARTIST_DEVICE:
                raise messaging.UnregisteredError('gone', cause=None, http_response=None)
            return self.record_push(message)

        with patch(f'{UTILS}.messaging.send', side_effect=reject_the_artists_device):
            artist = NotificationGateway.send(self.artist_uid, 't', 'm')
            customer = NotificationGateway.send(self.customer_uid, 't', 'm')
        self.assertFalse(artist['success'])
        self.assertTrue(customer['success'])
        self.assertIsNone(token_of(self.artist_uid))
        self.assertEqual(token_of(self.customer_uid), CUSTOMER_DEVICE)

    def test_deleting_the_artist_account_leaves_the_customers_notifications_working(self):
        resp = self.artist_client.delete(f'/artists/account/delete/?user_id={self.artist_uid}')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIsNone(token_of(self.artist_uid))
        self.assertEqual(token_of(self.customer_uid), CUSTOMER_DEVICE)
        gone = NotificationGateway.send(self.artist_uid, 't', 'm')
        still = NotificationGateway.send(self.customer_uid, 't', 'm')
        self.assertEqual(gone['reason'], 'No device token registered')
        self.assertTrue(still['success'])
        self.assertEqual([t for t, _, _ in self.pushes], [CUSTOMER_DEVICE])

    def test_deleting_the_customer_account_leaves_the_artists_notifications_working(self):
        resp = self.client.delete(f'/customers/account/delete/?user_id={self.customer_uid}')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertIsNone(token_of(self.customer_uid))
        self.assertEqual(token_of(self.artist_uid), ARTIST_DEVICE)
        self.assertTrue(NotificationGateway.send(self.artist_uid, 't', 'm')['success'])

    def test_a_token_both_apps_register_belongs_to_the_last_sign_in(self):
        # Pinned limit. Two apps normally have two tokens (different app ids). If they ever produced the same one, a
        # token has one owner at a time (the previous owner of a shared phone lets it go), so the last to sign in keeps it.
        with patch('sunndari_apps.authentication.views.send_otp_sms'):
            anon = APIClient()
            anon.post('/auth/phone-otp/request/', {'phone_number': SHARED, 'role': 'customer'}, format='json')
            code = User.objects.get(user_id=self.customer_uid).otp
            resp = anon.post('/auth/phone-otp/verify/', {'phone_number': SHARED, 'otp': str(code), 'role': 'customer',
                                                         'fcm_token': ARTIST_DEVICE}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(self.customer_uid), ARTIST_DEVICE)
        self.assertIsNone(token_of(self.artist_uid))


class SharedNumberTokenLifecycleTest(TestCase):
    """The device tokens through sign-in, refresh, logout-style clearing and a second device, on one number."""

    def setUp(self):
        self.anon = APIClient()
        patcher = patch('sunndari_apps.authentication.views.send_otp_sms')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.artist = User.objects.create(phone_number=SHARED, role='artist', name='Asha')
        self.customer = User.objects.create(phone_number=SHARED, role='customer', name='Chitra')
        for user, password in ((self.artist, 'Str0ng!Pass#9'), (self.customer, 'An0ther!Pass#7')):
            user.set_password(password)
            user.save()

    def otp_sign_in(self, user, token=None):
        User.objects.filter(user_id=user.user_id).update(otp_expiry=None)
        self.anon.post('/auth/phone-otp/request/', {'phone_number': SHARED, 'role': user.role}, format='json')
        body = {'phone_number': SHARED, 'otp': str(User.objects.get(user_id=user.user_id).otp), 'role': user.role}
        if token:
            body['fcm_token'] = token
        resp = self.anon.post('/auth/phone-otp/verify/', body, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()['data']

    def test_each_app_registers_its_own_token_at_sign_in_whichever_way_it_signs_in(self):
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        resp = self.anon.post('/auth/login/', {'username': SHARED, 'password': 'An0ther!Pass#7', 'role': 'customer',
                                               'fcm_token': CUSTOMER_DEVICE}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(self.artist.user_id), ARTIST_DEVICE)
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)

    def test_a_refreshed_token_in_one_app_leaves_the_other_apps_token_alone(self):
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        refresh = generate_refresh_token(User.objects.get(user_id=self.artist.user_id))
        User.objects.filter(user_id=self.artist.user_id).update(refresh_token=refresh)
        resp = self.anon.post('/auth/token/refresh/', {'refresh_token': refresh, 'fcm_token': 'artist-token-rotated'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(self.artist.user_id), 'artist-token-rotated')
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)

    def test_clearing_the_token_in_one_app_leaves_the_other_apps_token_and_a_later_sign_in_restores_it(self):
        artist = self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {artist['access_token']}")
        resp = client.put('/users/profile/update/', {'fcm_token': ''}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertFalse(token_of(self.artist.user_id))
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.assertEqual(token_of(self.artist.user_id), ARTIST_DEVICE)

    def test_a_second_device_replaces_only_that_accounts_token(self):
        # An account holds one device token and the latest sign-in wins (unchanged); the other role is not involved.
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        self.otp_sign_in(self.artist, 'artist-on-a-new-phone')
        self.assertEqual(token_of(self.artist.user_id), 'artist-on-a-new-phone')
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)

    def test_a_sign_in_that_does_not_say_which_role_changes_no_token(self):
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        resp = self.anon.post('/auth/login/', {'username': SHARED, 'password': 'Str0ng!Pass#9', 'fcm_token': 'intruder'}, format='json')
        self.assertEqual(resp.status_code, 400)
        resp = self.anon.post('/auth/phone-otp/verify/', {'phone_number': SHARED, 'otp': '123456', 'fcm_token': 'intruder'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(token_of(self.artist.user_id), ARTIST_DEVICE)
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)

    def test_a_failed_sign_in_in_one_role_changes_no_token_in_either(self):
        self.otp_sign_in(self.artist, ARTIST_DEVICE)
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        resp = self.anon.post('/auth/login/', {'username': SHARED, 'password': 'wrong-password-1', 'role': 'artist',
                                               'fcm_token': 'intruder'}, format='json')
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(token_of(self.artist.user_id), ARTIST_DEVICE)
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)

    def test_an_account_switched_off_in_one_role_gets_no_token_while_the_other_still_can(self):
        User.objects.filter(user_id=self.artist.user_id).update(is_active=False)
        resp = self.anon.post('/auth/login/', {'username': SHARED, 'password': 'Str0ng!Pass#9', 'role': 'artist',
                                               'fcm_token': ARTIST_DEVICE}, format='json')
        self.assertEqual(resp.status_code, 403)
        self.assertIsNone(token_of(self.artist.user_id))
        self.otp_sign_in(self.customer, CUSTOMER_DEVICE)
        self.assertEqual(token_of(self.customer.user_id), CUSTOMER_DEVICE)
