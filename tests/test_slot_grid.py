"""R8 and R7: appointments start on a 30-minute grid, the server builds the list of bookable slots, and the customer
app, the artist app and booking itself all judge a time through the same code.

Slot interval and service length are separate: a 90-minute service starts on the half hour and occupies three steps."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistAvailabilityBlock, ArtistProfile, PackageAddOn
from sunndari_apps.customers.models import Booking
from tests.booking_address import address_for
from tests.booking_paid import pay_booking
from tests.test_customers import (
    IST, make_artist, make_booking, make_customer, make_location_type, make_location_preference, make_package, make_schedule,
    make_sub_category, next_weekday, seed_booking_statuses,
)

AVAIL = '/customers/artists/availability/'
ARTIST_SLOTS = '/artists/availability/slots/'
BOOK = '/customers/bookings/create/'


def hhmm(slots):
    return [slot['startTime'][:5] for slot in slots]


class SlotGridBase(TestCase):

    def setUp(self):
        seed_booking_statuses()
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800110001')
        self.customer_client, self.customer = make_customer(phone_number='+919800110002')
        self.sub = make_sub_category()
        self.package = make_package(self.profile, sub_category=self.sub, price=1000, duration=60, name='Hour')
        self.long_package = make_package(self.profile, sub_category=self.sub, price=2000, duration=90, name='Ninety')
        self.odd_package = make_package(self.profile, sub_category=self.sub, price=800, duration=45, name='Forty five')
        self.home = make_location_type('Home Visit')
        self.studio = make_location_type('Studio')
        make_location_preference(self.profile, self.home)
        make_location_preference(self.profile, self.studio)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday(), start='09:00:00', end='13:00:00')

    def avail(self, client=None, artist_id=None, **query):
        query = {'artist_id': artist_id or self.profile.artist_id, 'booking_date': self.date.strftime('%d-%m-%y'), **query}
        return (client or self.customer_client).get(AVAIL, query)

    def slots(self, **query):
        response = self.avail(**query)
        self.assertEqual(response.status_code, 200, response.content)
        return hhmm(response.json()['data']['availableSlots'])

    def book(self, start, package=None, location=None, client=None, **extra):
        client = client or self.customer_client
        return client.post(BOOK, {
            'artist_id': self.profile.artist_id, 'package_id': (package or self.package).package_id,
            'location_type_id': (location or self.studio).location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': start, **address_for(client), **extra,
        }, format='json')

    def paid_booking(self, start, end, location=None, status='confirmed', buffers=(0, 0)):
        booking = make_booking(self.customer, self.profile, self.package, location or self.studio, self.date, start, end, status_name=status)
        Booking.objects.filter(booking_id=booking.booking_id).update(travel_minutes_before=buffers[0], return_buffer_minutes=buffers[1])
        pay_booking(booking.booking_id)
        return booking.booking_id


class SlotGridEnforcementTest(SlotGridBase):

    def test_starts_on_the_hour_and_half_hour_are_accepted(self):
        for start in ('09:00:00', '09:30:00', '10:00', '12:00:00'):
            response = self.book(start)
            self.assertEqual(response.status_code, 201, (start, response.content))

    def test_other_start_times_are_refused_with_a_clear_message(self):
        for start in ('09:15:00', '09:45:00', '10:05:00', '10:29:00', '09:00:30', '11:59:59', '09:01'):
            response = self.book(start)
            self.assertEqual(response.status_code, 400, start)
            self.assertIn(Constants.slot_not_on_grid, response.json()['message'], start)
        self.assertEqual(Booking.objects.count(), 0)

    def test_the_grid_is_the_gap_between_starts_not_the_length_of_the_service(self):
        # A 90-minute service starts on the half hour and occupies three steps: 10:30-12:00.
        self.assertEqual(self.book('10:30:00', package=self.long_package).status_code, 201)
        booking = Booking.objects.get()
        self.assertEqual((str(booking.start_time), str(booking.end_time)), ('10:30:00', '12:00:00'))
        pay_booking(booking.booking_id)
        self.assertEqual(self.book('11:30:00').status_code, 400)                   # inside it
        self.assertEqual(self.book('12:00:00').status_code, 201)                   # right after it

    def test_a_service_that_is_not_a_multiple_of_the_grid_still_starts_on_it(self):
        self.assertEqual(self.book('10:00:00', package=self.odd_package).status_code, 201)      # 10:00-10:45
        booking = Booking.objects.get()
        self.assertEqual(str(booking.end_time), '10:45:00')
        pay_booking(booking.booking_id)
        self.assertEqual(self.book('10:30:00').status_code, 400)
        self.assertEqual(self.book('11:00:00').status_code, 201)                   # the next grid start after 10:45

    def test_an_artist_cannot_propose_a_reschedule_off_the_grid(self):
        booking_id = self.paid_booking('10:00', '11:00')
        request = lambda start: self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': booking_id, 'proposed_date': self.date.strftime('%d-%m-%y'), 'proposed_start_time': start}, format='json')
        response = request('11:15:00')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.slot_not_on_grid, response.json()['message'])
        self.assertEqual(request('11:30:00').status_code, 201)

    def test_the_grid_follows_the_configured_interval(self):
        with patch.object(Configurations, 'slot_interval_minutes', 60):
            self.assertEqual(self.book('10:30:00').status_code, 400)
            self.assertEqual(self.book('10:00:00').status_code, 201)
            self.assertEqual(self.slots(), ['09:00', '10:00', '11:00', '12:00'])
            self.assertEqual(self.avail().json()['data']['slotIntervalMinutes'], 60)

    def test_booking_is_still_refused_inside_the_minimum_notice(self):
        soon = (timezone.now() + timedelta(hours=1)).astimezone(IST)
        snapped = soon.replace(second=0, microsecond=0) + timedelta(minutes=(30 - soon.minute % 30) % 30)
        make_schedule(self.profile, day_of_week=snapped.weekday(), start='00:00:00', end='23:59:00') if snapped.weekday() != self.date.weekday() else None
        response = self.customer_client.post(BOOK, {
            'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': self.studio.location_type_id,
            'booking_date': snapped.strftime('%d-%m-%y'), 'start_time': snapped.strftime('%H:%M:%S'), **address_for(self.customer_client)}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.booking_too_soon, response.json()['message'])


class SlotListTest(SlotGridBase):

    def test_an_empty_day_lists_every_half_hour_that_fits_the_default_length(self):
        data = self.avail().json()['data']
        self.assertEqual(data['slotIntervalMinutes'], 30)
        self.assertEqual(data['durationMinutes'], 30)
        self.assertEqual(hhmm(data['availableSlots']), ['09:00', '09:30', '10:00', '10:30', '11:00', '11:30', '12:00', '12:30'])
        self.assertEqual(data['availableSlots'][0], {'startTime': '09:00:00', 'endTime': '09:30:00'})

    def test_the_list_fits_the_length_of_the_package(self):
        self.assertEqual(self.slots(package_id=self.package.package_id), ['09:00', '09:30', '10:00', '10:30', '11:00', '11:30', '12:00'])
        data = self.avail(package_id=self.long_package.package_id).json()['data']
        self.assertEqual(data['durationMinutes'], 90)
        self.assertEqual(hhmm(data['availableSlots']), ['09:00', '09:30', '10:00', '10:30', '11:00', '11:30'])
        self.assertEqual(data['availableSlots'][-1]['endTime'], '13:00:00')           # the last one ends exactly at closing
        self.assertEqual(self.slots(package_id=self.odd_package.package_id)[-1], '12:00')   # 12:00-12:45 fits, 12:30-13:15 does not

    def test_add_ons_make_the_appointment_longer(self):
        addon = PackageAddOn().create(artist_id=self.profile.artist_id, name='Hair', price=Decimal('300'), duration_minutes=30,
                                      package_ids=[self.package.package_id])
        data = self.avail(package_id=self.package.package_id, addon_ids=str(addon)).json()['data']
        self.assertEqual(data['durationMinutes'], 90)
        self.assertEqual(hhmm(data['availableSlots'])[-1], '11:30')

    def test_the_window_edge_is_rounded_up_to_the_grid(self):
        from sunndari_apps.artists.models import ArtistAvailabilitySchedule
        ArtistAvailabilitySchedule.objects.filter(artist=self.profile, day_of_week=self.date.weekday()).update(start_time='09:15:00', end_time='11:10:00')
        self.assertEqual(self.slots(), ['09:30', '10:00', '10:30'])

    def test_a_day_with_no_schedule_or_a_whole_day_block_has_no_slots(self):
        other_day = self.date + timedelta(days=1)
        response = self.customer_client.get(AVAIL, {'artist_id': self.profile.artist_id, 'booking_date': other_day.strftime('%d-%m-%y')})
        self.assertEqual(response.json()['data']['availableSlots'], [])
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date)
        data = self.avail().json()['data']
        self.assertEqual((data['isBlocked'], data['availableSlots']), (True, []))

    def test_blocked_hours_remove_the_slots_they_touch(self):
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='10:00:00', end_time='11:00:00')
        self.assertEqual(self.slots(), ['09:00', '09:30', '11:00', '11:30', '12:00', '12:30'])
        self.assertEqual(self.slots(package_id=self.package.package_id), ['09:00', '11:00', '11:30', '12:00'])   # 09:30-10:30 touches the block

    def test_paid_and_confirmed_bookings_hold_their_slots_but_unpaid_and_cancelled_ones_do_not(self):
        self.paid_booking('10:00', '11:00')
        self.assertEqual(self.slots(), ['09:00', '09:30', '11:00', '11:30', '12:00', '12:30'])
        unpaid = make_booking(self.customer, self.profile, self.package, self.studio, self.date, '12:00', '13:00', status_name='pending')
        self.assertIn('12:00', self.slots())
        cancelled = self.paid_booking('11:00', '12:00')
        Booking.objects.filter(booking_id=cancelled).update(status=type(unpaid.status).objects.get(name='cancelled'))
        self.assertIn('11:00', self.slots())

    def test_a_home_visit_keeps_the_travel_and_return_buffers_free_but_a_studio_visit_does_not(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(travel_time_before_minutes=30, return_buffer_minutes=30)
        self.paid_booking('10:30', '11:30', location=self.home, buffers=(30, 30))            # occupies 10:00-12:00
        studio = self.slots(package_id=self.package.package_id, location_type_id=self.studio.location_type_id)
        home = self.slots(package_id=self.package.package_id, location_type_id=self.home.location_type_id)
        self.assertEqual(studio, ['09:00', '12:00'])                  # a studio visit must clear the 10:00-12:00 hold only
        # A Home Visit can sit right beside the booked one and share its trip (R5): just before it (09:00 leaves 30
        # minutes, 09:30 touches it), straight after it (11:30) and a little later (12:00). 10:00 and 10:30 overlap it.
        self.assertEqual(home, ['09:00', '09:30', '11:30', '12:00'])

    def test_the_slot_list_never_offers_the_past_or_the_minimum_notice(self):
        now = timezone.now().astimezone(IST)
        make_schedule(self.profile, day_of_week=now.weekday(), start='00:00:00', end='23:59:00') if now.weekday() != self.date.weekday() else None
        from sunndari_apps.artists.models import ArtistAvailabilitySchedule
        ArtistAvailabilitySchedule.objects.filter(artist=self.profile, day_of_week=now.weekday()).update(start_time='00:00:00', end_time='23:59:00')
        response = self.customer_client.get(AVAIL, {'artist_id': self.profile.artist_id, 'booking_date': now.strftime('%d-%m-%y')})
        self.assertEqual(response.status_code, 200, response.content)
        earliest = timezone.now() + timedelta(hours=Configurations.min_booking_advance_hours)
        for slot in response.json()['data']['availableSlots']:
            hour, minute = int(slot['startTime'][:2]), int(slot['startTime'][3:5])
            self.assertEqual(minute % 30, 0)
            self.assertGreaterEqual(Booking.to_aware(now.date(), now.replace(hour=hour, minute=minute, second=0).time()), earliest - timedelta(seconds=1))
        yesterday = (now - timedelta(days=1)).strftime('%d-%m-%y')
        past = self.customer_client.get(AVAIL, {'artist_id': self.profile.artist_id, 'booking_date': yesterday})
        self.assertEqual(past.json()['data']['availableSlots'], [])

    def test_a_slot_taken_after_it_was_listed_disappears_and_cannot_be_booked(self):
        self.assertIn('10:00', self.slots())
        self.paid_booking('10:00', '11:00')
        self.assertNotIn('10:00', self.slots())
        response = self.book('10:00:00')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.double_booking, response.json()['message'])

    def test_a_cancelled_booking_gives_its_slot_back(self):
        booking_id = self.paid_booking('10:00', '11:00')
        self.assertNotIn('10:00', self.slots())
        self.customer_client.put('/customers/bookings/cancel/', {'booking_id': booking_id, 'reason': 'x'}, format='json')
        self.assertIn('10:00', self.slots())

    def test_the_old_fields_are_still_there_for_older_apps(self):
        self.paid_booking('10:00', '11:00')
        data = self.avail().json()['data']
        for key in ('artistId', 'bookingDate', 'dayOfWeek', 'isBlocked', 'workingWindow', 'bookedRanges', 'blockedRanges',
                    'bufferBeforeMinutes', 'bufferAfterMinutes'):
            self.assertIn(key, data)
        self.assertEqual(data['bookedRanges'], [{'startTime': '10:00:00', 'endTime': '11:00:00'}])
        self.assertEqual(data['workingWindow']['startTime'], '09:00:00')

    def test_availability_is_never_cached(self):
        self.assertEqual(self.avail()['Cache-Control'], 'no-store')
        self.assertEqual(self.artist_client.get(ARTIST_SLOTS, {'booking_date': self.date.strftime('%d-%m-%y')})['Cache-Control'], 'no-store')
        self.assertIn('serverTime', self.avail().json()['data'])


class SlotListIsWhatBookingAcceptsTest(SlotGridBase):
    """The point of R7: for every grid time, the list says "free" exactly when booking would succeed."""

    def check_every_grid_time(self, **extra):
        listed = set(self.slots(**{k: v for k, v in extra.items() if k in ('package_id', 'location_type_id', 'addon_ids')}))
        package = extra.get('package')
        location = extra.get('location')
        for minutes in range(8 * 60, 15 * 60, 30):                 # also times outside the working window
            start = f'{minutes // 60:02d}:{minutes % 60:02d}'
            response = self.book(start + ':00', package=package, location=location)
            if response.status_code == 201:
                Booking.objects.filter(booking_id=response.data['data']['booking_id']).delete()   # an unpaid booking holds nothing; tidy anyway
            self.assertEqual(response.status_code == 201, start in listed, (start, response.status_code, response.json().get('message'), sorted(listed)))

    def test_on_an_empty_day(self):
        self.check_every_grid_time(package_id=self.package.package_id)
        self.check_every_grid_time(package_id=self.long_package.package_id, package=self.long_package)

    def test_with_bookings_blocks_and_buffers(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(travel_time_before_minutes=30, return_buffer_minutes=30)
        self.paid_booking('10:30', '11:30', location=self.home, buffers=(30, 30))
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='12:30:00', end_time='13:00:00')
        for package, location in ((self.package, self.studio), (self.package, self.home), (self.long_package, self.home), (self.odd_package, self.studio)):
            self.check_every_grid_time(package_id=package.package_id, location_type_id=location.location_type_id, package=package, location=location)

    def test_with_add_ons(self):
        addon = PackageAddOn().create(artist_id=self.profile.artist_id, name='Hair', price=Decimal('300'), duration_minutes=45,
                                      package_ids=[self.package.package_id])
        self.paid_booking('11:00', '12:00')
        listed = set(self.slots(package_id=self.package.package_id, addon_ids=str(addon)))
        for minutes in range(8 * 60, 15 * 60, 30):
            start = f'{minutes // 60:02d}:{minutes % 60:02d}'
            response = self.book(start + ':00', addon_ids=[addon])
            self.assertEqual(response.status_code == 201, start in listed, (start, response.json().get('message')))


class ArtistSlotsTest(SlotGridBase):

    def artist_slots(self, client=None, **query):
        query = {'booking_date': self.date.strftime('%d-%m-%y'), **query}
        return (client or self.artist_client).get(ARTIST_SLOTS, query)

    def test_the_artist_sees_exactly_what_a_customer_sees(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(travel_time_before_minutes=30, return_buffer_minutes=30)
        self.paid_booking('10:30', '11:30', location=self.home, buffers=(30, 30))
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='12:30:00', end_time='13:00:00')
        for query in ({}, {'package_id': self.package.package_id}, {'package_id': self.long_package.package_id, 'location_type_id': self.home.location_type_id}):
            artist = self.artist_slots(**query)
            customer = self.avail(**query)
            self.assertEqual(artist.status_code, 200, artist.content)
            a, c = artist.json()['data'], customer.json()['data']
            a.pop('serverTime'), c.pop('serverTime')
            self.assertEqual(a, c, query)

    def test_the_artist_still_sees_their_day_when_they_are_hidden_from_customers(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(is_accepting_bookings=False)
        self.assertEqual(self.avail().status_code, 400)                                  # customers no longer find them
        response = self.artist_slots()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['data']['availableSlots'])

    def test_it_works_on_the_artists_own_day_only(self):
        other_client, _, other = make_artist(phone_number='+919800110009')
        make_schedule(other, day_of_week=self.date.weekday(), start='14:00:00', end='16:00:00')
        data = self.artist_slots(client=other_client).json()['data']
        self.assertEqual(data['artistId'], other.artist_id)
        self.assertEqual(hhmm(data['availableSlots']), ['14:00', '14:30', '15:00', '15:30'])
        self.assertEqual(self.artist_slots().json()['data']['artistId'], self.profile.artist_id)

    def test_other_roles_and_anonymous_callers_are_refused(self):
        self.assertEqual(self.artist_slots(client=self.customer_client).status_code, 400)
        self.assertEqual(self.artist_slots(client=APIClient()).status_code, 401)

    def test_bad_input_is_refused(self):
        self.assertEqual(self.artist_client.get(ARTIST_SLOTS).status_code, 400)
        self.assertEqual(self.artist_client.get(ARTIST_SLOTS, {'booking_date': '2026-13-45'}).status_code, 400)
        self.assertEqual(self.artist_client.get(ARTIST_SLOTS, {'booking_date': 'tomorrow'}).status_code, 400)


class SlotInputValidationTest(SlotGridBase):

    def test_package_add_on_and_location_inputs_are_checked(self):
        other_client, _, other = make_artist(phone_number='+919800110010')
        theirs = make_package(other, sub_category=self.sub, price=500, duration=30, name='Theirs')
        inactive = make_package(self.profile, sub_category=self.sub, price=500, duration=30, name='Off', is_active=False)
        unlinked = PackageAddOn().create(artist_id=self.profile.artist_id, name='Unlinked', price=Decimal('10'), duration_minutes=15, package_ids=[])
        bad = [
            {'package_id': theirs.package_id}, {'package_id': inactive.package_id}, {'package_id': 999999},
            {'package_id': self.package.package_id, 'addon_ids': str(unlinked)},
            {'package_id': self.package.package_id, 'addon_ids': '999999'},
            {'package_id': self.package.package_id, 'addon_ids': 'a,b'},
            {'package_id': self.package.package_id, 'addon_ids': '1,1'},
            {'package_id': self.package.package_id, 'addon_ids': ','.join(str(i) for i in range(1, 13))},
            {'addon_ids': '1'},
            {'location_type_id': 999999},
            {'package_id': 'abc'}, {'location_type_id': 'abc'},
        ]
        for query in bad:
            for response in (self.avail(**query), self.artist_client.get(ARTIST_SLOTS, {'booking_date': self.date.strftime('%d-%m-%y'), **query})):
                self.assertEqual(response.status_code, 400, (query, response.content))
        self.assertLess(self.avail(addon_ids=',,').status_code, 500)

    def test_nothing_is_changed_by_asking(self):
        before = Booking.objects.count()
        for _ in range(3):
            self.avail(package_id=self.package.package_id)
        self.assertEqual(Booking.objects.count(), before)

    def test_a_hidden_artist_cannot_be_probed_by_a_customer(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(is_accepting_bookings=False)
        response = self.avail(package_id=self.package.package_id)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('availableSlots', response.content.decode())


class ParseAddonIdsTest(TestCase):

    def test_the_list_is_read_strictly(self):
        from sunndari_apps.customers.availability import parse_addon_ids
        self.assertEqual(parse_addon_ids(''), [])
        self.assertEqual(parse_addon_ids(' 1, 2 ,3 '), [1, 2, 3])
        self.assertEqual(parse_addon_ids(',,'), [])
        for bad in ('1,1', 'a', '1,b', '-1', '1.5', ','.join(str(i) for i in range(1, 12))):
            with self.assertRaises(ValueError, msg=bad):
                parse_addon_ids(bad)
        self.assertEqual(len(parse_addon_ids(','.join(str(i) for i in range(1, 11)))), 10)
