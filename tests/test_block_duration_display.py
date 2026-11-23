"""Feature 3 of the three-requirement round: "an artist's 30-minute block appears as 3 hours in the Customer App".

The backend stores and returns the block as exactly what the artist sent. What a customer can see as "gone" is the list
of start times: a Home Visit may not run into a block, so its travel before and return after, and its own length, widen
the set of start times that are refused around a block. These tests pin both facts so the two can never be confused: the
block itself is always 30 minutes, and the refused start times follow the booking arithmetic, nothing more."""
from datetime import time

from django.test import TestCase

from tests.test_customers import (
    make_artist, make_customer, make_location_type, make_package, make_schedule, make_sub_category, next_weekday,
)


class ThirtyMinuteBlockTest(TestCase):

    def setUp(self):
        self.artist_client, _, self.profile = make_artist(phone_number='+919000009200')
        self.customer_client, _ = make_customer(phone_number='+919000009201')
        self.day = next_weekday(3)
        make_schedule(self.profile, day_of_week=self.day.weekday(), start='08:00:00', end='20:00:00')
        self.sub = make_sub_category()
        self.home = make_location_type('Home Visit')
        self.studio = make_location_type('In-Salon')
        resp = self.artist_client.post('/artists/availability/block/add/', {
            'block_date': self.day.strftime('%Y-%m-%d'), 'start_time': '10:00:00', 'end_time': '10:30:00'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)

    def set_buffers(self, before, after):
        self.profile.travel_time_before_minutes, self.profile.return_buffer_minutes = before, after
        self.profile.save()

    def availability(self, duration, location):
        package = make_package(self.profile, sub_category=self.sub, price=1000, duration=duration)
        resp = self.customer_client.get('/customers/artists/availability/', {
            'artist_id': self.profile.artist_id, 'booking_date': self.day.strftime('%d-%m-%y'),
            'package_id': package.package_id, 'location_type_id': location.location_type_id})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.data['data']

    @staticmethod
    def refused_starts(data):
        offered = {s['startTime'] for s in data['availableSlots']}
        grid = [time(h, m) for h in range(8, 20) for m in (0, 30)]
        return [t for t in grid if t not in offered and (t.hour * 60 + t.minute + data['durationMinutes']) <= 20 * 60]

    def test_the_block_is_stored_and_listed_as_exactly_thirty_minutes(self):
        rows = self.artist_client.get('/artists/availability/block/get_all/').data['data']
        row = rows[0] if isinstance(rows, list) else rows['data'][0]
        self.assertEqual((str(row['start_time'] if 'start_time' in row else row['startTime']), str(row['end_time'] if 'end_time' in row else row['endTime'])),
                         ('10:00:00', '10:30:00'))

    def test_the_customer_is_told_the_block_is_thirty_minutes_whatever_the_package_or_buffers(self):
        self.set_buffers(60, 60)
        for duration, location in [(30, self.studio), (120, self.studio), (120, self.home)]:
            data = self.availability(duration, location)
            self.assertEqual(data['blockedRanges'], [{'startTime': time(10, 0), 'endTime': time(10, 30)}], (duration, location.name))

    def test_a_thirty_minute_service_refuses_only_the_start_inside_the_block(self):
        self.set_buffers(60, 60)
        self.assertEqual(self.refused_starts(self.availability(30, self.studio)), [time(10, 0)])

    def test_a_studio_service_ignores_travel_buffers(self):
        self.set_buffers(60, 60)
        self.assertEqual(self.refused_starts(self.availability(60, self.studio)), [time(9, 30), time(10, 0)])

    def test_a_home_visit_refuses_the_starts_whose_travel_and_service_would_touch_the_block(self):
        # 60 min service, 45 min travel before, 45 min back: it occupies [start-45, start+105]. Touching 10:00-10:30
        # means start in (08:15, 11:15), so 08:30 .. 11:00 on the 30-minute grid: three hours of refused starts for a
        # block of thirty minutes, which is the arithmetic of the booking and not a longer block.
        self.set_buffers(45, 45)
        self.assertEqual(self.refused_starts(self.availability(60, self.home)),
                         [time(8, 30), time(9, 0), time(9, 30), time(10, 0), time(10, 30), time(11, 0)])
