from datetime import datetime, time, timedelta

from django.utils import timezone

from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.artists.models.availability_block import ArtistAvailabilityBlock
from sunndari_apps.artists.models.availability_schedule import ArtistAvailabilitySchedule
from sunndari_apps.core.models.location_type import LocationType
from sunndari_apps.customers.models.booking import Booking, IST
from sunndari.config import Configurations
from sunndari.constants import Constants


def slot_end_time(booking_date, start_time, duration_minutes: int):
    """End time of a slot; a slot may not run past midnight."""
    start_dt = datetime.combine(booking_date, start_time)
    end_dt = start_dt + timedelta(minutes=duration_minutes)
    if end_dt.date() != booking_date:
        raise ValueError(Constants.slot_unavailable)
    return end_dt.time()


def minutes_of(moment) -> int:
    return moment.hour * 60 + moment.minute


def buffers_for(location_name, artist) -> tuple:
    """(travel_before, return_buffer) in minutes that apply to a booking at this location.
    Only Home Visits involve travelling; a studio appointment blocks no extra time."""
    if location_name == 'Home Visit':
        return artist.travel_time_before_minutes or 0, artist.return_buffer_minutes or 0
    return 0, 0


class Appointment:
    """One appointment as the slot rules weigh it, in minutes of the day: when it runs, the travel it needs before it and
    the return it needs after it (the snapshot taken when it was booked), and whether it is a Home Visit."""
    __slots__ = ('start', 'end', 'travel', 'ret', 'home')

    def __init__(self, start: int, end: int, travel: int = 0, ret: int = 0, home: bool = False):
        self.start, self.end, self.travel, self.ret, self.home = start, end, travel or 0, ret or 0, home


def chain_windows(appointments: list) -> list:
    """Groups a day's appointments into the stretches the artist is out for, and returns one
    (window_from, window_to, members) per stretch, members being indexes into `appointments`.

    CONSECUTIVE HOME VISITS FORM ONE CHAIN. Two Home Visits chain when they do not overlap and the gap between them is at
    most the earlier one's return buffer plus the later one's travel buffer: the artist simply goes from one customer to
    the next. Travel time is then counted only before the FIRST visit of a chain and return time only after the LAST;
    nothing is added in between. Anything else (a studio, In-Salon or event appointment, a longer gap, or appointments
    that overlap) starts a new stretch with its own travel and return, so an appointment that is not a Home Visit still
    needs the travel before it and the return after the previous visit.

    Because a gap bigger than that sum leaves room for both trips, and a smaller one is chained, two stretches can never
    overlap unless the appointments themselves do. Removing an appointment from the middle of a chain therefore never
    creates a clash."""
    order = sorted(range(len(appointments)), key=lambda i: (appointments[i].start, appointments[i].end))
    chains = []
    for index in order:
        current = appointments[index]
        if chains:
            previous = appointments[chains[-1][-1]]
            gap = current.start - previous.end
            if previous.home and current.home and 0 <= gap <= previous.ret + current.travel:
                chains[-1].append(index)
                continue
        chains.append([index])
    return [
        (appointments[members[0]].start - appointments[members[0]].travel, appointments[members[-1]].end + appointments[members[-1]].ret, members)
        for members in chains
    ]


class ArtistDay:
    """One artist's day as the slot rules see it: blocked dates and hours, the working window for that weekday, and the
    appointments that hold the calendar. Booking, rescheduling and the bookable-slot list all judge a time through
    this one class, so what the apps are shown as free is exactly what the server accepts.

    The window and blocks are loaded on creation; the bookings are loaded separately (load_bookings), because a booking
    must lock them while a list of free slots must not."""

    def __init__(self, artist_id: int, booking_date, exclude_booking_id: int = None):
        self.artist_id = artist_id
        self.booking_date = booking_date
        self.exclude_booking_id = exclude_booking_id
        self.blocks = list(ArtistAvailabilityBlock.objects.filter(
            artist_id=artist_id, block_date=booking_date,
        ).values('start_time', 'end_time'))
        self.schedule = ArtistAvailabilitySchedule.objects.filter(
            artist_id=artist_id, day_of_week=booking_date.weekday(), is_active=True,
        ).first()
        self.appointments = None

    def load_bookings(self, lock: bool = False) -> None:
        """The appointments that hold the calendar (paid or confirmed). Bookings made before buffers existed carry no
        snapshot (None) and count as zero. Same-day comparison only, like the rest of the slot rules."""
        # Locking goes through the manager first, exactly as the booking check always did, so the lock order stays
        # artist row, then bookings. The Home Visit type is looked up on its own, not joined, so no extra table is locked.
        bookings = (Booking.objects.select_for_update() if lock else Booking.objects.all()).filter(
            artist_id=self.artist_id, booking_date=self.booking_date,
        ).filter(Booking.blocking_filter())
        if self.exclude_booking_id:
            bookings = bookings.exclude(booking_id=self.exclude_booking_id)
        home_types = set(LocationType.objects.filter(name=LocationType.HOME_VISIT).values_list('location_type_id', flat=True))
        self.appointments = [
            Appointment(
                minutes_of(b.start_time), minutes_of(b.end_time), b.travel_minutes_before, b.return_buffer_minutes,
                home=b.location_type_id in home_types,
            )
            for b in list(bookings)
        ]

    def window_problem(self, start_time, end_time):
        """None when the time fits the artist's working window and no whole-day block, else the reason (a message
        constant). Timed blocks are judged in placement_problem, because what a block must clear depends on whether this
        appointment joins a chain."""
        if any(block['start_time'] is None for block in self.blocks):
            return Constants.slot_unavailable
        schedule = self.schedule
        if not schedule or schedule.start_time > start_time or end_time > schedule.end_time:
            return Constants.slot_unavailable
        return None

    def placement_problem(self, start_time, end_time, travel_before: int = 0, return_buffer: int = 0, is_home: bool = False):
        """None when the appointment fits among the day's others and the artist's blocked hours, else the reason.

        The appointment is added to the day and the chains are worked out again (see chain_windows). It must then keep
        clear of every other stretch, and the time it adds to its own stretch (travel before it if it comes first,
        return after it if it comes last, nothing if it sits inside a chain) must keep clear of any blocked hours."""
        appointments = list(self.appointments) + [
            Appointment(minutes_of(start_time), minutes_of(end_time), travel_before, return_buffer, home=is_home),
        ]
        mine_index = len(appointments) - 1
        windows = chain_windows(appointments)
        mine = next(window for window in windows if mine_index in window[2])
        members = mine[2]
        own_from = minutes_of(start_time) - ((travel_before or 0) if members[0] == mine_index else 0)
        own_to = minutes_of(end_time) + ((return_buffer or 0) if members[-1] == mine_index else 0)
        for block in self.blocks:
            if minutes_of(block['start_time']) < own_to and minutes_of(block['end_time']) > own_from:
                return Constants.slot_unavailable
        for window in windows:
            if window is not mine and window[0] < mine[1] and window[1] > mine[0]:
                return Constants.double_booking
        return None

    def blocked_ranges(self) -> list:
        """The stretches the artist is out for on this day, as (from, to) minutes, clamped to the day: what other
        appointments must stay clear of (a chain counts once, with travel only before it and return only after it)."""
        return [
            (max(0, window[0]), min(24 * 60 - 1, window[1])) for window in chain_windows(self.appointments or [])
        ]


def on_slot_grid(start_time) -> bool:
    return start_time.second == 0 and start_time.microsecond == 0 and minutes_of(start_time) % Configurations.slot_interval_minutes == 0


def validate_slot(
    artist_id: int, booking_date, start_time, end_time, exclude_booking_id: int = None,
    travel_before: int = 0, return_buffer: int = 0, is_home: bool = False, enforce_grid: bool = True,
) -> None:
    """The single definition of "this artist can take an appointment here", shared by new
    bookings and reschedules: starts on the slot grid, not a blocked date or blocked hours, inside the artist's working
    window for that weekday, and not overlapping another active booking, where back-to-back Home Visits share their
    travel and return (see chain_windows). `is_home` says whether this appointment is a Home Visit.

    Must be called inside transaction.atomic(): it locks the artist's active bookings for
    the day (select_for_update) so two concurrent requests can't both claim the slot.

    `enforce_grid` is switched off only when a customer accepts a reschedule: the artist's request was already checked
    against the grid when it was made, so the only requests that can fail it are ones made before the grid rule existed,
    and a time both sides already agreed on must not become impossible to accept."""
    if enforce_grid and not on_slot_grid(start_time):
        raise ValueError(Constants.slot_not_on_grid)
    day = ArtistDay(artist_id, booking_date, exclude_booking_id)
    problem = day.window_problem(start_time, end_time)
    if problem:
        raise ValueError(problem)

    # Lock the artist's own row first. Locking only their existing bookings (below) locks nothing when
    # the day is still empty, so two simultaneous first requests would both pass. Every booking for
    # one artist now queues behind this row lock (effective on PostgreSQL; SQLite serialises writers).
    ArtistProfile.objects.select_for_update().filter(artist_id=artist_id).first()
    day.load_bookings(lock=True)
    problem = day.placement_problem(start_time, end_time, travel_before, return_buffer, is_home)
    if problem:
        raise ValueError(problem)


def available_slots(
    artist_id: int, booking_date, duration_minutes: int, travel_before: int = 0, return_buffer: int = 0,
    is_home: bool = False, now=None,
) -> list:
    """Every start time on the slot grid at which an appointment of this length can be booked right now, as
    (start, end) pairs: the same tests as validate_slot, plus 'not in the past and not sooner than the minimum notice'.
    Read-only: it locks nothing, so a slot listed here can still be taken a moment later; the booking itself is checked
    again under lock."""
    now = now or timezone.now()
    today = now.astimezone(IST).date()
    duration = max(int(duration_minutes), 1)
    if booking_date < today:
        return []
    day = ArtistDay(artist_id, booking_date)
    if day.schedule is None:
        return []
    day.load_bookings()
    interval = Configurations.slot_interval_minutes
    window_start, window_end = minutes_of(day.schedule.start_time), minutes_of(day.schedule.end_time)
    earliest = now + timedelta(hours=Configurations.min_booking_advance_hours)
    slots = []
    first = -(-window_start // interval) * interval                  # the first grid step inside the window
    for begin in range(first, window_end - duration + 1, interval):
        finish = begin + duration                                    # never past the window end, so never past midnight
        start_time, end_time = time(begin // 60, begin % 60), time(finish // 60, finish % 60)
        if Booking.to_aware(booking_date, start_time) < earliest:
            continue
        if day.window_problem(start_time, end_time) or day.placement_problem(start_time, end_time, travel_before, return_buffer, is_home):
            continue
        slots.append((start_time, end_time))
    return slots


def booking_conflicts(booking) -> bool:
    """True when another booking that holds the calendar (paid or confirmed) leaves no room for this one, judged by the
    same rules as a new booking (chained Home Visits, buffers included). Used at payment time, because an unpaid booking
    does not reserve its slot: the slot may have been taken by someone else between booking and paying."""
    ArtistProfile.objects.select_for_update().filter(artist_id=booking.artist_id).first()
    day = ArtistDay(booking.artist_id, booking.booking_date, exclude_booking_id=booking.booking_id)
    day.load_bookings()
    is_home = booking.location_type_id in set(
        LocationType.objects.filter(name=LocationType.HOME_VISIT).values_list('location_type_id', flat=True)
    )
    return day.placement_problem(
        booking.start_time, booking.end_time, booking.travel_minutes_before or 0, booking.return_buffer_minutes or 0, is_home,
    ) == Constants.double_booking
