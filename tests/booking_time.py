"""Appointment times for tests.

"Now plus N hours" lands anywhere on the clock, including late at night, where a service that would run past midnight cannot be
booked (the artist's day ends at 23:59, and travel buffers count). A test written against such a time passes at one hour of the
day and fails at another. Tests that only need a far-future slot use far_start(); tests that need a booking that is running
right now use running_start()."""
from datetime import timedelta


def far_start(now_ist, hours_ahead: int, extra_days: int = 0):
    """An appointment "about `hours_ahead` hours from now" that does not depend on what time of day the test runs: the day is
    the one that many hours ahead rounded up (so it is never sooner than asked), and the time is 08:00 plus half an hour for
    every hour of `hours_ahead` within its day (08:00 to 19:30). Different `hours_ahead` values therefore never land on the same
    slot, and nothing lands late at night, where a service that would run past midnight cannot be booked. `now_ist` is an
    aware datetime in the zone the tests book in (IST)."""
    days = -(-hours_ahead // 24) + extra_days
    morning = now_ist.replace(hour=8, minute=0, second=0, microsecond=0)
    return morning + timedelta(days=days, minutes=30 * (hours_ahead % 24))


def running_start(near, minutes: int):
    """A start time for a booking that must be "running now" (so the artist can start it): `near`, or earlier if `near` is so
    late that a service of `minutes` (plus the artist's buffers) would run past midnight. Such a booking cannot exist (the
    artist's day ends at 23:59), and the test helpers that write start and end times straight into the booking would otherwise
    store an end time that wraps to the same date's small hours, which makes every PIN look already expired."""
    latest = near.replace(hour=23, minute=59, second=0, microsecond=0) - timedelta(minutes=minutes + 30)
    return min(near, latest)
