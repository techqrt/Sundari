"""When an artist accepts a booking, the customer gets a real Firebase push (not only a row in the notifications table):
`type=booking_confirmed`, `booking_id` and `role=customer`, sent to the customer's own device and nobody else's, only after the
acceptance really happened, and never twice for a retry. Firebase itself is replaced here (it is switched off under the test
runner); everything else is the real code."""
from unittest.mock import patch

from django.test import TestCase
from firebase_admin import messaging

from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.customers.models import Booking
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.notifications.utils import NotificationService
from tests.booking_address import address_for
from tests.booking_paid import pay_booking
from tests.test_customers import (
    make_artist, make_customer, make_location_preference, make_location_type, make_package, make_schedule,
    next_weekday, seed_booking_statuses, seed_payment_statuses,
)

STATUS = '/artists/bookings/update_status/'
CUSTOMER_TOKEN, ARTIST_TOKEN, OTHER_TOKEN = 'token-customer', 'token-artist', 'token-other-customer'


class PushFixture(TestCase):
    """A paid booking request waiting for the artist, three people with a device token each, and a fake Firebase."""

    def setUp(self):
        seed_booking_statuses()
        seed_payment_statuses()
        for name in ('pending', 'approved', 'rejected', 'suspended'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name.title()})
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919900060001')
        self.customer_client, self.customer_user = make_customer(phone_number='+919900060002')
        _, self.other_user = make_customer(phone_number='+919900060003')
        self.package = make_package(self.profile, price=1500)
        self.location = make_location_type('Studio')
        make_location_preference(self.profile, self.location)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday())
        User.objects.filter(pk=self.customer_user.pk).update(fcm_token=CUSTOMER_TOKEN)
        User.objects.filter(pk=self.artist_user.pk).update(fcm_token=ARTIST_TOKEN)
        User.objects.filter(pk=self.other_user.pk).update(fcm_token=OTHER_TOKEN)
        self.sent = []
        self.send_error = None
        init = patch('sunndari_apps.notifications.utils.FirebaseUtils._ensure_initialized')
        send = patch('sunndari_apps.notifications.utils.messaging.send', side_effect=self._fake_send)
        mirror = patch('sunndari_apps.notifications.utils.NotificationFirebaseUtils.sync_notification')     # the Firestore copy, not what is tested
        for patcher in (init, send, mirror):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fake_send(self, message):
        if self.send_error:
            raise self.send_error
        self.sent.append(message)
        return f'projects/test/messages/{len(self.sent)}'

    def booking(self, paid=True, hour=10):
        resp = self.customer_client.post('/customers/bookings/create/', {
            **address_for(self.customer_client), 'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
            'location_type_id': self.location.location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': f'{hour:02d}:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        booking_id = resp.data['data']['booking_id']
        if paid:
            pay_booking(booking_id)
        self.sent.clear()                      # whatever the payment sent is not what these tests look at
        return booking_id

    def accept(self, booking_id, client=None):
        return (client or self.artist_client).put(STATUS, {'booking_id': booking_id, 'status': 'confirmed'}, format='json')

    def confirmed_pushes(self):
        return [m for m in self.sent if m.data.get('type') == 'booking_confirmed']


class CustomerGetsARealPushOnAcceptanceTest(PushFixture):

    def test_accepting_sends_one_firebase_push_with_the_agreed_payload_to_the_customers_device(self):
        booking_id = self.booking()
        self.assertEqual(self.accept(booking_id).status_code, 200)
        pushes = self.confirmed_pushes()
        self.assertEqual(len(pushes), 1)
        push = pushes[0]
        self.assertEqual(push.token, CUSTOMER_TOKEN)
        self.assertEqual((push.data['type'], push.data['booking_id'], push.data['role']), ('booking_confirmed', str(booking_id), 'customer'))
        self.assertEqual(push.data['bookingId'], str(booking_id))               # the key the apps already read is still there
        self.assertEqual(push.notification.title, 'Booking confirmed')

    def test_the_notification_row_records_that_firebase_accepted_it(self):
        booking_id = self.booking()
        self.accept(booking_id)
        row = Notification.objects.get(user=self.customer_user, type='booking_confirmed', booking_id=booking_id)
        self.assertEqual((row.delivery_status, row.fcm_message_id), ('sent', 'projects/test/messages/1'))

    def test_no_one_else_is_pushed_not_the_artist_and_not_another_customer(self):
        self.accept(self.booking())
        self.assertEqual({m.token for m in self.sent}, {CUSTOMER_TOKEN})
        self.assertNotIn(ARTIST_TOKEN, {m.token for m in self.sent})
        self.assertNotIn(OTHER_TOKEN, {m.token for m in self.sent})
        self.assertFalse(Notification.objects.filter(user=self.other_user, type='booking_confirmed').exists())

    def test_each_booking_pushes_its_own_id(self):
        first, second = self.booking(hour=9), self.booking(hour=14)
        self.accept(first)
        self.accept(second)
        self.assertEqual([m.data['booking_id'] for m in self.confirmed_pushes()], [str(first), str(second)])


class NoPushWhenAcceptanceDidNotHappenTest(PushFixture):

    def test_an_unpaid_booking_cannot_be_accepted_and_sends_nothing(self):
        booking_id = self.booking(paid=False)
        self.assertEqual(self.accept(booking_id).status_code, 400)
        self.assertEqual(self.sent, [])
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'pending')

    def test_another_artist_cannot_accept_and_sends_nothing(self):
        booking_id = self.booking()
        rival_client, _, _ = make_artist(phone_number='+919900060009')
        self.assertGreaterEqual(self.accept(booking_id, client=rival_client).status_code, 400)
        self.assertEqual(self.sent, [])
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'pending')

    def test_a_customer_cannot_accept_their_own_booking_and_sends_nothing(self):
        booking_id = self.booking()
        self.assertGreaterEqual(self.accept(booking_id, client=self.customer_client).status_code, 400)
        self.assertEqual(self.sent, [])

    def test_a_missing_or_junk_booking_sends_nothing(self):
        for booking_id in (999999, 0, -1):
            self.assertGreaterEqual(self.accept(booking_id).status_code, 400)
        self.assertEqual(self.sent, [])

    def test_declining_sends_the_cancelled_push_not_the_confirmed_one(self):
        booking_id = self.booking()
        self.artist_client.put(STATUS, {'booking_id': booking_id, 'status': 'cancelled', 'reason': 'busy'}, format='json')
        self.assertEqual(self.confirmed_pushes(), [])


class RetriesAndBadDevicesTest(PushFixture):

    def test_a_repeated_acceptance_is_refused_and_pushes_only_once(self):
        booking_id = self.booking()
        self.assertEqual(self.accept(booking_id).status_code, 200)
        for _ in range(3):
            self.assertEqual(self.accept(booking_id).status_code, 400)
        self.assertEqual(len(self.confirmed_pushes()), 1)
        self.assertEqual(Notification.objects.filter(type='booking_confirmed', booking_id=booking_id).count(), 1)

    def test_a_customer_with_no_device_token_still_has_the_booking_accepted_and_the_failure_is_recorded(self):
        User.objects.filter(pk=self.customer_user.pk).update(fcm_token=None)
        booking_id = self.booking()
        self.assertEqual(self.accept(booking_id).status_code, 200)
        self.assertEqual(self.sent, [])
        row = Notification.objects.get(type='booking_confirmed', booking_id=booking_id)
        self.assertEqual(row.delivery_status, 'failed')
        self.assertIn('No device token', row.failure_reason)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'confirmed')

    def test_an_expired_device_token_is_cleared_and_the_acceptance_still_succeeds(self):
        booking_id = self.booking()
        self.send_error = messaging.UnregisteredError('token expired')
        self.assertEqual(self.accept(booking_id).status_code, 200)
        self.customer_user.refresh_from_db()
        self.assertIsNone(self.customer_user.fcm_token)
        self.assertEqual(Notification.objects.get(type='booking_confirmed', booking_id=booking_id).delivery_status, 'failed')
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'confirmed')

    def test_firebase_being_down_never_fails_the_acceptance(self):
        booking_id = self.booking()
        self.send_error = RuntimeError('FCM unavailable')
        self.assertEqual(self.accept(booking_id).status_code, 200)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'confirmed')
        self.assertEqual(Notification.objects.get(type='booking_confirmed', booking_id=booking_id).delivery_status, 'failed')


class RoleInEveryPushTest(PushFixture):
    """`role` comes from the recipient's own account, so it is right for artists too (used by the approval push) and cannot be set by a caller."""

    def test_a_push_to_an_artist_says_role_artist_and_a_push_to_a_customer_says_customer(self):
        NotificationService.notify(user_id=self.artist_user.user_id, title='t', message='m', type='generic')
        NotificationService.notify(user_id=self.customer_user.user_id, title='t', message='m', type='generic')
        self.assertEqual([(m.token, m.data['role']) for m in self.sent], [(ARTIST_TOKEN, 'artist'), (CUSTOMER_TOKEN, 'customer')])

    def test_a_push_without_a_booking_has_no_booking_id_key(self):
        NotificationService.notify(user_id=self.artist_user.user_id, title='t', message='m', type='generic')
        self.assertNotIn('booking_id', self.sent[0].data)
        self.assertNotIn('bookingId', self.sent[0].data)
