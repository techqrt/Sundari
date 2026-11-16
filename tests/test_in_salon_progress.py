"""R6: an In-Salon booking goes Confirmed -> Start Service -> Completed. There is no On My Way and no Arrived (the
customer comes to the artist), so the Start PIN is issued when the artist taps Start Service. Home Visit and On-Site
Event keep their steps exactly as before."""
from datetime import timedelta

from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.customers.models import Booking
from sunndari_apps.notifications.models.notification import Notification
from tests.booking_proof import upload_proof
from tests.booking_address import address_for
from tests.test_e2e_salon_lifecycle import SalonLifecycleBase

REQUEST = '/artists/bookings/start_pin/request/'
VERIFY = '/artists/bookings/start_pin/verify/'
ON_MY_WAY = '/artists/bookings/on_my_way/'
ARRIVED = '/artists/bookings/arrived/'


class InSalonProgressTest(SalonLifecycleBase):

    def setUp(self):
        super().setUp()
        self.salon_id = self.add_salon('Studio')

    # -- helpers -----------------------------------------------------------------------------------------------
    def confirmed_in_salon(self, hours_ahead=3):
        booking_id = self.book(self.salon_type, self.start_at(hours_ahead), salon_address_id=self.salon_id).data['data']['booking_id']
        self.pay(booking_id)
        resp = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        return booking_id

    def confirmed_other(self, location_type, hours_ahead=3):
        booking_id = self.book(location_type, self.start_at(hours_ahead), **address_for(self.customer_client)).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        return booking_id

    def move_to(self, booking_id, hours_from_now):
        """Brings the appointment to hours_from_now, keeping its length: the end moves with the start (a PIN's expiry is
        worked out from the end, so leaving the old end behind made these tests depend on the time of day)."""
        when = self.start_at(hours_from_now)
        length = Booking.objects.get(booking_id=booking_id)
        duration = (length.end_time.hour * 60 + length.end_time.minute) - (length.start_time.hour * 60 + length.start_time.minute)
        end = min(when + timedelta(minutes=max(duration, 1)), when.replace(hour=23, minute=59))
        Booking.objects.filter(booking_id=booking_id).update(booking_date=when.date(), start_time=when.time(), end_time=end.time())

    def put(self, url, booking_id, client=None, **extra):
        return (client or self.artist_client).put(url, {'booking_id': booking_id, **extra}, format='json')

    def booking(self, booking_id):
        return Booking.objects.get(booking_id=booking_id)

    # -- the In-Salon path -------------------------------------------------------------------------------------
    def test_full_in_salon_flow_confirmed_start_completed(self):
        chosen = self.page_salons()[0]
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        response = self.put(REQUEST, booking_id)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['message'], 'Start Service PIN sent to the customer')
        booking = self.booking(booking_id)
        self.assertIsNotNone(booking.start_service_pin)
        self.assertIsNone(booking.arrived_at)                       # nobody "arrived"
        self.assertIsNone(booking.on_my_way_at)
        self.assertEqual(booking.status.name, 'confirmed')
        self.assertTrue(Notification.objects.filter(booking_id=booking_id, type='start_pin_ready', user_id=self.customer.user_id).exists())
        pin = self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': booking_id}).data['data']['startServicePin']
        self.assertEqual(pin, booking.start_service_pin)
        verify = self.put(VERIFY, booking_id, start_service_pin=pin)
        self.assertEqual(verify.status_code, 200, verify.content)
        booking = self.booking(booking_id)
        self.assertEqual(booking.status.name, 'in_progress')
        self.assertIsNotNone(booking.service_started_at)
        self.assertIsNone(booking.start_service_pin)                # single-use
        self.assertTrue(Notification.objects.filter(booking_id=booking_id, type='service_started').exists())
        self.assertEqual(upload_proof(self.artist_client, booking_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', booking_id).status_code, 200)
        completion = self.customer_client.get('/customers/bookings/completion_pin/', {'booking_id': booking_id}).data['data']['completionPin']
        done = self.put('/artists/bookings/completion_pin/verify/', booking_id, completion_pin=completion)
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual(self.booking(booking_id).status.name, 'completed')
        self.assert_both_see(booking_id, chosen)

    def test_on_my_way_and_arrived_are_refused_for_in_salon(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        for url in (ON_MY_WAY, ARRIVED):
            response = self.put(url, booking_id)
            self.assertEqual(response.status_code, 400, url)
            self.assertIn(Constants.in_salon_no_travel_steps, response.json()['message'])
        booking = self.booking(booking_id)
        self.assertIsNone(booking.on_my_way_at)
        self.assertIsNone(booking.arrived_at)
        self.assertEqual(booking.status.name, 'confirmed')

    def test_verifying_before_requesting_is_refused_with_a_clear_message(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        response = self.put(VERIFY, booking_id, start_service_pin=1234)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_not_requested, response.json()['message'])
        self.assertEqual(self.booking(booking_id).status.name, 'confirmed')

    def test_a_wrong_pin_is_refused_and_counted(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        pin = self.booking(booking_id).start_service_pin
        wrong = 1000 if pin != 1000 else 1001
        response = self.put(VERIFY, booking_id, start_service_pin=wrong)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_invalid, response.json()['message'])
        self.assertEqual(self.booking(booking_id).start_pin_attempts, 1)
        self.assertEqual(self.booking(booking_id).status.name, 'confirmed')

    def test_five_wrong_pins_lock_the_start(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        pin = self.booking(booking_id).start_service_pin
        wrong = 1000 if pin != 1000 else 1001
        for _ in range(5):
            self.put(VERIFY, booking_id, start_service_pin=wrong)
        locked = self.put(VERIFY, booking_id, start_service_pin=pin)
        self.assertEqual(locked.status_code, 400)
        self.assertIn(Constants.account_locked, locked.json()['message'])

    def test_an_expired_pin_is_refused(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        Booking.objects.filter(booking_id=booking_id).update(start_pin_expiry=timezone.now() - timedelta(minutes=1))
        pin = self.booking(booking_id).start_service_pin
        response = self.put(VERIFY, booking_id, start_service_pin=pin)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_invalid, response.json()['message'])

    def test_a_pin_cannot_be_used_twice(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        pin = self.booking(booking_id).start_service_pin
        self.assertEqual(self.put(VERIFY, booking_id, start_service_pin=pin).status_code, 200)
        again = self.put(VERIFY, booking_id, start_service_pin=pin)
        self.assertEqual(again.status_code, 400)

    # -- when Start Service is allowed -------------------------------------------------------------------------
    def test_start_is_refused_when_too_early(self):
        booking_id = self.confirmed_in_salon(hours_ahead=30)
        response = self.put(REQUEST, booking_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_too_early, response.json()['message'])
        self.assertIsNone(self.booking(booking_id).start_service_pin)

    def test_start_is_allowed_inside_the_two_hour_window_and_a_little_late(self):
        booking_id = self.confirmed_in_salon()
        for hours in (1.5, 0, -0.25):
            self.move_to(booking_id, hours)
            Booking.objects.filter(booking_id=booking_id).update(start_service_pin=None, start_pin_expiry=None)
            Notification.objects.filter(booking_id=booking_id).delete()
            self.assertEqual(self.put(REQUEST, booking_id).status_code, 200, hours)

    def test_start_is_refused_once_the_booking_is_missed(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, -72)
        response = self.put(REQUEST, booking_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.booking_expired, response.json()['message'])

    def test_start_needs_a_confirmed_booking(self):
        pending = self.book(self.salon_type, self.start_at(3), salon_address_id=self.salon_id).data['data']['booking_id']
        self.move_to(pending, 1)
        self.pay(pending)                                           # paid but the artist has not accepted
        response = self.put(REQUEST, pending)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_request_not_allowed, response.json()['message'])
        cancelled = self.confirmed_in_salon(hours_ahead=6)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': cancelled, 'status': 'cancelled'}, format='json')
        self.move_to(cancelled, 1)
        self.assertEqual(self.put(REQUEST, cancelled).status_code, 400)

    def test_start_cannot_be_requested_again_once_the_service_runs(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        pin = self.booking(booking_id).start_service_pin
        self.put(VERIFY, booking_id, start_service_pin=pin)
        response = self.put(REQUEST, booking_id)
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_request_not_allowed, response.json()['message'])

    def test_asking_again_resends_the_same_pin_but_not_within_a_minute(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.assertEqual(self.put(REQUEST, booking_id).status_code, 200)
        pin = self.booking(booking_id).start_service_pin
        too_soon = self.put(REQUEST, booking_id)
        self.assertEqual(too_soon.status_code, 400)
        self.assertIn(Constants.contact_change_wait, too_soon.json()['message'])
        Notification.objects.filter(booking_id=booking_id, type='start_pin_ready').update(created_at=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.put(REQUEST, booking_id).status_code, 200)
        self.assertEqual(self.booking(booking_id).start_service_pin, pin)          # same PIN, attempts not refreshed
        self.assertEqual(Notification.objects.filter(booking_id=booking_id, type='start_pin_ready').count(), 2)

    def test_a_repeat_request_does_not_reset_the_attempt_counter(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        pin = self.booking(booking_id).start_service_pin
        self.put(VERIFY, booking_id, start_service_pin=1000 if pin != 1000 else 1001)
        Notification.objects.filter(booking_id=booking_id).update(created_at=timezone.now() - timedelta(minutes=2))
        self.put(REQUEST, booking_id)
        self.assertEqual(self.booking(booking_id).start_pin_attempts, 1)

    # -- who may call it ---------------------------------------------------------------------------------------
    def test_another_artists_booking_and_other_roles_are_refused(self):
        from tests.test_customers import make_artist
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        other_client, _, _ = make_artist(phone_number='+919800070099')
        self.assertEqual(self.put(REQUEST, booking_id, client=other_client).status_code, 400)
        self.assertEqual(self.put(REQUEST, booking_id, client=self.customer_client).status_code, 400)
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().put(REQUEST, {'booking_id': booking_id}, format='json').status_code, 401)
        self.assertIsNone(self.booking(booking_id).start_service_pin)

    def test_unknown_and_malformed_booking_ids_are_refused(self):
        for value in (999999, 0, -1, 'abc', None):
            response = self.artist_client.put(REQUEST, {'booking_id': value}, format='json')
            self.assertEqual(response.status_code, 400, value)
        self.assertEqual(self.artist_client.put(REQUEST, {}, format='json').status_code, 400)

    def test_the_customer_sees_no_pin_until_it_is_requested(self):
        booking_id = self.confirmed_in_salon()
        response = self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': booking_id})
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.start_pin_not_available, response.json()['message'])

    # -- the other booking types keep their steps ------------------------------------------------------------
    def test_home_visit_is_unchanged_and_cannot_use_start_service_without_arriving(self):
        booking_id = self.confirmed_other(self.home_type)
        refused = self.put(REQUEST, booking_id)
        self.assertEqual(refused.status_code, 400)
        self.assertIn(Constants.start_pin_request_in_salon_only, refused.json()['message'])
        self.move_to(booking_id, 1)
        early_verify = self.put(VERIFY, booking_id, start_service_pin=1234)
        self.assertEqual(early_verify.status_code, 400)
        self.assertIn(Constants.start_pin_verify_not_allowed, early_verify.json()['message'])
        self.assertEqual(self.put(ON_MY_WAY, booking_id).status_code, 200)
        self.assertEqual(self.put(ARRIVED, booking_id).status_code, 200)
        pin = self.booking(booking_id).start_service_pin
        self.assertIsNotNone(pin)
        self.assertEqual(self.put(VERIFY, booking_id, start_service_pin=pin).status_code, 200)
        self.assertEqual(self.booking(booking_id).status.name, 'in_progress')

    def test_on_site_event_is_unchanged(self):
        booking_id = self.confirmed_other(self.event_type, hours_ahead=5)
        self.move_to(booking_id, 1)
        self.assertEqual(self.put(REQUEST, booking_id).status_code, 400)
        self.assertEqual(self.put(ON_MY_WAY, booking_id).status_code, 200)
        self.assertEqual(self.put(ARRIVED, booking_id).status_code, 200)
        pin = self.booking(booking_id).start_service_pin
        r = self.put(VERIFY, booking_id, start_service_pin=pin)
        self.assertEqual(r.status_code, 200)

    # -- bookings that were part-way through under the old rule -------------------------------------------
    def test_an_in_salon_booking_already_marked_arrived_can_still_start_with_its_pin(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        Booking.objects.filter(booking_id=booking_id).update(
            on_my_way_at=timezone.now(), arrived_at=timezone.now(), start_service_pin=4321,
            start_pin_expiry=timezone.now() + timedelta(hours=3))
        self.assertEqual(self.put(VERIFY, booking_id, start_service_pin=4321).status_code, 200)
        self.assertEqual(self.booking(booking_id).status.name, 'in_progress')

    def test_an_in_salon_booking_marked_only_on_my_way_can_move_on_with_start_service(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        Booking.objects.filter(booking_id=booking_id).update(on_my_way_at=timezone.now())
        self.assertEqual(self.put(ARRIVED, booking_id).status_code, 400)
        self.assertEqual(self.put(REQUEST, booking_id).status_code, 200)

    def test_issue_start_pin_keeps_a_valid_pin(self):
        booking_id = self.confirmed_in_salon()
        booking = self.booking(booking_id)
        self.assertTrue(Booking.issue_start_pin(booking_id, booking.booking_date, booking.end_time))
        pin = self.booking(booking_id).start_service_pin
        self.assertFalse(Booking.issue_start_pin(booking_id, booking.booking_date, booking.end_time))
        self.assertEqual(self.booking(booking_id).start_service_pin, pin)
        Booking.objects.filter(booking_id=booking_id).update(start_pin_expiry=timezone.now() - timedelta(minutes=1))
        self.assertTrue(Booking.issue_start_pin(booking_id, booking.booking_date, booking.end_time))

    def test_a_new_pin_after_the_old_one_expired_starts_with_a_clean_slate(self):
        booking_id = self.confirmed_in_salon()
        self.move_to(booking_id, 1)
        self.put(REQUEST, booking_id)
        Booking.objects.filter(booking_id=booking_id).update(
            start_pin_expiry=timezone.now() - timedelta(minutes=1), start_pin_attempts=5,
            start_pin_locked_until=timezone.now() + timedelta(minutes=20))
        Notification.objects.filter(booking_id=booking_id).update(created_at=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.put(REQUEST, booking_id).status_code, 200)
        booking = self.booking(booking_id)
        self.assertEqual(booking.start_pin_attempts, 0)
        self.assertIsNone(booking.start_pin_locked_until)
        self.assertEqual(self.put(VERIFY, booking_id, start_service_pin=booking.start_service_pin).status_code, 200)
