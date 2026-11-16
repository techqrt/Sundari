"""R5: consecutive Home Visits form one chain. Travel time is added only before the first visit and return time only after
the last; nothing is added in between. Two Home Visits chain when they do not overlap and the gap between them is at most
the earlier one's return buffer plus the later one's travel buffer. Anything else keeps its own travel and return.

Artist buffers here are 30 minutes before and 30 after, so the chain gap is 0 to 60 minutes."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile
from sunndari_apps.customers.models import Booking
from sunndari_apps.customers.slot_rules import Appointment, chain_windows
from tests.booking_address import address_for
from tests.booking_paid import pay_booking
from tests.test_customers import (
    make_artist, make_booking, make_customer, make_location_type, make_location_preference, make_package, make_schedule,
    make_sub_category, next_weekday, seed_booking_statuses,
)

AVAIL = '/customers/artists/availability/'
BOOK = '/customers/bookings/create/'


def hm(minutes):
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


class ChainWindowsRulesTest(TestCase):
    """The pure rule, without the database."""

    def appt(self, start, end, home=True, travel=30, ret=30):
        return Appointment(start * 60 // 60, end, travel if home else 0, ret if home else 0, home=home)

    def H(self, start, end, travel=30, ret=30):
        return Appointment(start, end, travel, ret, home=True)

    def S(self, start, end):
        return Appointment(start, end, 0, 0, home=False)

    def windows(self, *appointments):
        return [(w[0], w[1], w[2]) for w in chain_windows(list(appointments))]

    def test_one_visit_is_its_own_trip(self):
        self.assertEqual(self.windows(self.H(600, 660)), [(570, 690, [0])])

    def test_back_to_back_visits_share_one_trip(self):
        self.assertEqual(self.windows(self.H(600, 660), self.H(660, 720)), [(570, 750, [0, 1])])

    def test_a_gap_up_to_the_two_buffers_still_chains(self):
        self.assertEqual(len(self.windows(self.H(600, 660), self.H(690, 750))), 1)      # gap 30
        self.assertEqual(len(self.windows(self.H(600, 660), self.H(720, 780))), 1)      # gap 60 = 30 + 30, the limit
        self.assertEqual(len(self.windows(self.H(600, 660), self.H(721, 780))), 2)      # gap 61: separate trips

    def test_separate_trips_when_the_gap_is_larger_never_overlap(self):
        windows = self.windows(self.H(600, 660), self.H(721, 780))
        self.assertEqual(windows, [(570, 690, [0]), (691, 810, [1])])                    # 690 < 691: the artist gets home and leaves again

    def test_a_long_chain_adds_travel_only_at_the_ends(self):
        windows = self.windows(self.H(600, 660), self.H(660, 720), self.H(750, 810), self.H(840, 900))
        self.assertEqual(windows, [(570, 930, [0, 1, 2, 3])])

    def test_overlapping_visits_never_chain(self):
        self.assertEqual(len(self.windows(self.H(600, 660), self.H(630, 690))), 2)

    def test_a_studio_booking_never_joins_a_chain_in_either_direction(self):
        self.assertEqual(len(self.windows(self.H(600, 660), self.S(660, 720))), 2)       # home then studio
        self.assertEqual(len(self.windows(self.S(540, 600), self.H(600, 660))), 2)       # studio then home
        self.assertEqual(len(self.windows(self.S(540, 600), self.S(600, 660))), 2)

    def test_visits_either_side_of_a_studio_booking_stay_separate_trips(self):
        windows = self.windows(self.H(480, 540), self.S(600, 660), self.H(720, 780))
        self.assertEqual(len(windows), 3)

    def test_different_buffer_snapshots_use_the_earlier_return_plus_the_later_travel(self):
        a, b = self.H(600, 660, travel=10, ret=20), self.H(700, 760, travel=15, ret=5)       # gap 40 > 20 + 15
        self.assertEqual(len(self.windows(a, b)), 2)
        b = self.H(695, 760, travel=15, ret=5)                                                  # gap 35 = 20 + 15
        self.assertEqual(len(self.windows(a, b)), 1)

    def test_zero_buffers_chain_only_when_touching(self):
        self.assertEqual(len(self.windows(self.H(600, 660, 0, 0), self.H(660, 720, 0, 0))), 1)
        self.assertEqual(len(self.windows(self.H(600, 660, 0, 0), self.H(661, 720, 0, 0))), 2)

    def test_order_of_input_does_not_matter(self):
        a, b, c = self.H(600, 660), self.H(660, 720), self.H(720, 780)
        self.assertEqual(self.windows(c, a, b), [(570, 810, [1, 2, 0])])

    def test_no_appointments_no_windows(self):
        self.assertEqual(chain_windows([]), [])


class ChainBase(TestCase):

    def setUp(self):
        seed_booking_statuses()
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800120001')
        ArtistProfile.objects.filter(pk=self.profile.pk).update(travel_time_before_minutes=30, return_buffer_minutes=30)
        self.profile.refresh_from_db()
        self.package = make_package(self.profile, sub_category=make_sub_category(), price=1000, duration=60)
        self.home = make_location_type('Home Visit')
        self.studio = make_location_type('Studio')
        make_location_preference(self.profile, self.home)
        make_location_preference(self.profile, self.studio)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday(), start='06:00:00', end='22:00:00')
        self.customers = [make_customer(phone_number=f'+9198001200{i:02d}')[0] for i in range(10, 16)]
        self.customer_user = make_customer(phone_number='+919800120099')[1]

    def book(self, start, location=None, who=0, pay=True):
        client = self.customers[who]
        response = client.post(BOOK, {
            'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
            'location_type_id': (location or self.home).location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': start, **address_for(client),
        }, format='json')
        if pay and response.status_code == 201:
            pay_booking(response.data['data']['booking_id'])
        return response

    def ids(self):
        return list(Booking.objects.order_by('booking_id').values_list('booking_id', flat=True))

    def avail(self, **query):
        response = self.customers[0].get(AVAIL, {'artist_id': self.profile.artist_id, 'booking_date': self.date.strftime('%d-%m-%y'), **query})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']


class HomeVisitChainTest(ChainBase):

    # -- the approved rule, end to end ------------------------------------------------------------------------------
    def test_the_example_from_the_requirement(self):
        # Artist -> A -> B -> C -> Artist: travel before A, return after C, nothing between.
        self.assertEqual(self.book('10:00:00').status_code, 201)            # A 10:00-11:00
        self.assertEqual(self.book('11:00:00').status_code, 201)            # B 11:00-12:00
        self.assertEqual(self.book('12:00:00').status_code, 201)            # C 12:00-13:00
        data = self.avail()
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in data['blockedRanges']], [('09:30', '13:30')])
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in data['bookedRanges']],
                         [('10:00', '11:00'), ('11:00', '12:00'), ('12:00', '13:00')])
        # the artist is not free for a studio booking until the return trip is done
        self.assertEqual(self.book('13:00:00', location=self.studio, who=1).status_code, 400)
        self.assertEqual(self.book('13:30:00', location=self.studio, who=1).status_code, 201)
        # and nothing can be squeezed in before the first travel
        self.assertEqual(self.book('09:00:00', location=self.studio, who=2).status_code, 400)
        self.assertEqual(self.book('08:30:00', location=self.studio, who=2).status_code, 201)

    def test_a_gap_up_to_the_two_buffers_still_shares_the_trip(self):
        self.assertEqual(self.book('10:00:00').status_code, 201)
        self.assertEqual(self.book('12:00:00').status_code, 201)            # gap 60 = return 30 + travel 30: still one trip
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']], [('09:30', '13:30')])

    def test_a_bigger_gap_is_a_separate_trip_with_its_own_travel_and_return(self):
        self.assertEqual(self.book('10:00:00').status_code, 201)
        self.assertEqual(self.book('12:30:00').status_code, 201)            # gap 90 > 60: the artist goes home and comes back
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']],
                         [('09:30', '11:30'), ('12:00', '14:00')])

    def test_overlapping_visits_are_refused(self):
        self.assertEqual(self.book('10:00:00').status_code, 201)
        response = self.book('10:30:00')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.double_booking, response.json()['message'])

    def test_a_visit_can_be_added_in_front_of_a_chain_and_in_the_middle_of_a_gap(self):
        self.assertEqual(self.book('12:00:00').status_code, 201)
        self.assertEqual(self.book('11:00:00').status_code, 201)            # ends as the other starts: chains in front
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']], [('10:30', '13:30')])
        self.assertEqual(self.book('09:00:00', who=1).status_code, 201)     # gap 60 before the chain: joins it too
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']], [('08:30', '13:30')])

    def test_a_visit_that_fills_a_gap_joins_two_chains_into_one(self):
        self.assertEqual(self.book('08:00:00').status_code, 201)
        self.assertEqual(self.book('12:00:00', who=1).status_code, 201)     # gap 180: two separate trips
        self.assertEqual(len(self.avail()['blockedRanges']), 2)
        self.assertEqual(self.book('10:00:00', who=2).status_code, 201)     # 09:00 end -> 10:00 (60), 11:00 end -> 12:00 (60)
        self.assertEqual([(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']], [('07:30', '13:30')])

    # -- other booking types keep their own travel and return -------------------------------------------------------
    def test_a_studio_booking_next_to_a_home_visit_still_needs_the_trip_either_side(self):
        self.assertEqual(self.book('10:00:00', location=self.studio).status_code, 201)       # 10:00-11:00 at the studio
        self.assertEqual(self.book('11:00:00').status_code, 400)                              # home visit needs 30 minutes travel
        self.assertEqual(self.book('11:30:00', who=1).status_code, 201)
        self.assertEqual(self.book('12:30:00', location=self.studio, who=2).status_code, 400)  # the home visit's return runs to 13:00
        self.assertEqual(self.book('13:00:00', location=self.studio, who=2).status_code, 201)

    def test_visits_around_a_studio_booking_are_separate_trips(self):
        self.assertEqual(self.book('08:00:00').status_code, 201)             # home 08:00-09:00, back by 09:30
        self.assertEqual(self.book('09:30:00', location=self.studio, who=1).status_code, 201)
        self.assertEqual(self.book('10:30:00', who=2).status_code, 400)       # travel from 10:00 clashes with the studio booking
        self.assertEqual(self.book('11:00:00', who=2).status_code, 201)

    # -- cancelling, rescheduling and paying -------------------------------------------------------------------------
    def test_cancelling_the_middle_of_a_chain_never_creates_a_clash(self):
        for start, who in (('10:00:00', 0), ('11:00:00', 1), ('12:00:00', 2)):
            self.book(start, who=who)
        middle = self.ids()[1]
        Booking.objects.filter(booking_id=middle).update(status=type(Booking.objects.get(booking_id=middle).status).objects.get(name='cancelled'))
        blocked = [(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']]
        self.assertEqual(blocked, [('09:30', '13:30')])                       # gap now 60: still one trip
        self.assertEqual(self.book('11:00:00', who=3).status_code, 201)       # and the freed hour can be booked again

    def test_cancelling_the_middle_of_a_wide_chain_splits_it_cleanly(self):
        # A 10:00-11:00, B 11:00-12:30 (90 min), C 12:30-13:30. Without B the gap A->C is 90 minutes: two trips.
        self.book('10:00:00')
        package_90 = make_package(self.profile, sub_category=make_sub_category(), price=1500, duration=90, name='Ninety')
        response = self.customers[1].post(BOOK, {
            'artist_id': self.profile.artist_id, 'package_id': package_90.package_id, 'location_type_id': self.home.location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '11:00:00', **address_for(self.customers[1])}, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        pay_booking(response.data['data']['booking_id'])
        self.book('12:30:00', who=2)
        self.assertEqual(len(self.avail()['blockedRanges']), 1)
        Booking.objects.filter(booking_id=response.data['data']['booking_id']).update(
            status=type(Booking.objects.get(booking_id=response.data['data']['booking_id']).status).objects.get(name='cancelled'))
        windows = [(r['startTime'][:5], r['endTime'][:5]) for r in self.avail()['blockedRanges']]
        self.assertEqual(windows, [('09:30', '11:30'), ('12:00', '14:00')])    # two trips, not overlapping
        self.assertLessEqual(windows[0][1], windows[1][0])

    def test_unpaid_bookings_do_not_form_chains_or_block(self):
        self.book('10:00:00', pay=False)
        self.assertEqual(self.avail()['blockedRanges'], [])
        self.assertEqual(self.book('10:00:00', who=1).status_code, 201)

    def test_a_chain_member_can_be_rescheduled_within_the_chain_rules(self):
        self.book('10:00:00'), self.book('11:00:00', who=1), self.book('12:00:00', who=2)
        middle = self.ids()[1]
        Booking.objects.filter(booking_id=middle).update(status=type(Booking.objects.get(booking_id=middle).status).objects.get(name='confirmed'))
        request = lambda start: self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': middle, 'proposed_date': self.date.strftime('%d-%m-%y'), 'proposed_start_time': start}, format='json')
        self.assertEqual(request('10:30:00').status_code, 400)               # overlaps the first visit
        self.assertEqual(request('14:00:00').status_code, 201)               # after the chain, gap 60: joins it

    def test_a_chain_member_can_be_moved_back_to_its_own_slot_ignoring_itself(self):
        self.book('10:00:00'), self.book('11:00:00', who=1), self.book('12:00:00', who=2)
        middle = self.ids()[1]
        Booking.objects.filter(booking_id=middle).update(status=type(Booking.objects.get(booking_id=middle).status).objects.get(name='confirmed'))
        response = self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': middle, 'proposed_date': self.date.strftime('%d-%m-%y'), 'proposed_start_time': '11:00:00'}, format='json')
        self.assertNotIn(Constants.double_booking, response.content.decode())      # its own slot is never a clash with itself

    def test_the_payment_time_clash_check_uses_the_same_chain_rule(self):
        from sunndari_apps.customers.slot_rules import booking_conflicts
        self.book('10:00:00')
        chained = self.book('11:00:00', who=1, pay=False)                    # back to back: no clash
        clashing = self.book('10:30:00', who=2, pay=False)                   # overlaps the paid one
        self.assertEqual((chained.status_code, clashing.status_code), (201, 400))
        self.assertFalse(booking_conflicts(Booking.objects.get(booking_id=chained.data['data']['booking_id'])))

    def test_a_booking_that_became_possible_through_chaining_survives_paying_for_it(self):
        from sunndari_apps.customers.slot_rules import booking_conflicts
        self.book('10:00:00')
        pending = make_booking(self.customer_user, self.profile, self.package, self.home, self.date, '11:00', '12:00', status_name='pending')
        Booking.objects.filter(booking_id=pending.booking_id).update(travel_minutes_before=30, return_buffer_minutes=30)
        pending.refresh_from_db()
        self.assertFalse(booking_conflicts(pending))
        overlapping = make_booking(self.customer_user, self.profile, self.package, self.home, self.date, '10:30', '11:30', status_name='pending')
        Booking.objects.filter(booking_id=overlapping.booking_id).update(travel_minutes_before=30, return_buffer_minutes=30)
        overlapping.refresh_from_db()
        self.assertTrue(booking_conflicts(overlapping))

    # -- the server's slot list follows the same rule ---------------------------------------------------------------
    def test_the_slot_list_offers_the_times_that_chain(self):
        self.book('10:00:00')
        home = [s['startTime'][:5] for s in self.avail(package_id=self.package.package_id, location_type_id=self.home.location_type_id)['availableSlots']]
        studio = [s['startTime'][:5] for s in self.avail(package_id=self.package.package_id, location_type_id=self.studio.location_type_id)['availableSlots']]
        for start in ('08:00', '08:30', '09:00', '11:00', '11:30', '12:00'):
            self.assertIn(start, home, start)                                # back-to-back and within the chain gap
        for start in ('09:30', '10:00', '10:30'):
            self.assertNotIn(start, home, start)                             # overlap the 10:00 visit
        self.assertNotIn('11:00', studio)                                    # a studio booking cannot share the trip
        self.assertIn('11:30', studio)

    def test_for_every_half_hour_the_list_says_free_exactly_when_booking_succeeds(self):
        self.book('10:00:00'), self.book('13:00:00', who=1), self.book('15:00:00', location=self.studio, who=2)
        for location in (self.home, self.studio):
            listed = {s['startTime'][:5] for s in self.avail(package_id=self.package.package_id, location_type_id=location.location_type_id)['availableSlots']}
            for minutes in range(6 * 60, 22 * 60, 30):
                response = self.book(hm(minutes) + ':00', location=location, who=3, pay=False)
                if response.status_code == 201:
                    Booking.objects.filter(booking_id=response.data['data']['booking_id']).delete()
                self.assertEqual(response.status_code == 201, hm(minutes) in listed, (location.name, hm(minutes), response.json().get('message')))

    def test_blocked_hours_are_judged_against_the_time_a_visit_adds(self):
        from sunndari_apps.artists.models import ArtistAvailabilityBlock
        self.book('10:00:00')                                               # trip 09:30-11:30
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='12:00:00', end_time='12:30:00')
        # 11:00-12:00 chains onto the first visit (no travel added) and its return (12:00-12:30) would hit the block
        self.assertEqual(self.book('11:00:00', who=1).status_code, 400)
        # a visit placed in the middle of the chain adds nothing, so a block that only touches its buffers does not matter
        ArtistAvailabilityBlock.objects.all().delete()
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='13:00:00', end_time='13:30:00')
        self.assertEqual(self.book('11:00:00', who=2).status_code, 201)     # return would end 12:30 < 13:00: fine

    def test_a_visit_joining_after_a_chain_adds_no_travel_so_a_block_inside_the_earlier_visit_does_not_matter(self):
        from sunndari_apps.artists.models import ArtistAvailabilityBlock
        self.book('10:00:00')
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='10:30:00', end_time='10:45:00')
        # 11:00 chains straight after 10:00-11:00: it adds no travel, so its own window starts at 11:00, clear of the block
        self.assertEqual(self.book('11:00:00', who=1).status_code, 201)

    def test_a_visit_joining_before_a_chain_adds_no_return_so_a_block_inside_the_later_visit_does_not_matter(self):
        from sunndari_apps.artists.models import ArtistAvailabilityBlock
        self.book('11:00:00')
        ArtistAvailabilityBlock.objects.create(artist=self.profile, block_date=self.date, start_time='11:10:00', end_time='11:20:00')
        # 10:00-11:00 chains straight before it: it adds no return, so its own window ends at 11:00, clear of the block
        self.assertEqual(self.book('10:00:00', who=1).status_code, 201)

    def test_a_pending_studio_booking_next_to_a_paid_home_visit_is_judged_as_a_studio_booking(self):
        from sunndari_apps.customers.slot_rules import booking_conflicts
        self.book('10:00:00')                                                # home 10:00-11:00, return until 11:30
        pending = make_booking(self.customer_user, self.profile, self.package, self.studio, self.date, '11:00', '12:00', status_name='pending')
        self.assertTrue(booking_conflicts(pending))                           # a studio booking cannot share the trip

    def test_rescheduling_next_to_another_home_visit_chains_for_both_the_request_and_the_acceptance(self):
        from sunndari_apps.customers.models import BookingReschedule
        self.book('10:00:00')                                                # H1 10:00-11:00
        moving = self.book('15:00:00', who=1)                                # the visit that will move
        moving_id = moving.data['data']['booking_id']
        Booking.objects.filter(booking_id=moving_id).update(status=type(Booking.objects.get(booking_id=moving_id).status).objects.get(name='confirmed'))
        request = self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': moving_id, 'proposed_date': self.date.strftime('%d-%m-%y'), 'proposed_start_time': '11:00:00'}, format='json')
        self.assertEqual(request.status_code, 201, request.content)           # straight after H1: one trip
        accepted = self.customers[1].put('/customers/bookings/reschedule/respond/', {
            'reschedule_id': request.data['data']['reschedule_id'], 'decision': 'accepted'}, format='json')
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertEqual(str(Booking.objects.get(booking_id=moving_id).start_time), '11:00:00')


class LegacyDataTest(ChainBase):
    """Bookings made before this rule carry their own buffer snapshots; they are read the same way."""

    def test_bookings_without_a_snapshot_count_as_zero_buffers(self):
        # A home visit made before buffers existed (no snapshot) followed by a home visit now.
        old = make_booking(self.customer_user, self.profile, self.package, self.home, self.date, '10:00', '11:00', status_name='confirmed')
        pay_booking(old.booking_id)
        self.assertIsNone(Booking.objects.get(booking_id=old.booking_id).travel_minutes_before)
        self.assertEqual(self.book('11:00:00').status_code, 201)             # chains: gap 0 <= 0 + 30
        self.assertEqual(self.book('11:00:00', who=1).status_code, 400)      # overlaps the one just made
