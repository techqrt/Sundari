from datetime import timedelta

from django.utils import timezone

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models.addon import PackageAddOn
from sunndari_apps.artists.models.availability_block import ArtistAvailabilityBlock
from sunndari_apps.artists.models.availability_schedule import ArtistAvailabilitySchedule
from sunndari_apps.artists.models.pricing_package import PricingPackage
from sunndari_apps.core.models.location_type import LocationType
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.slot_rules import available_slots, buffers_for


def parse_addon_ids(text: str) -> list:
    """'1,2,3' -> [1, 2, 3]; empty -> []. Anything else is a validation error, so a garbled list is never half used."""
    ids = []
    for part in (text or '').split(','):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError(Constants.data_no_match)
        ids.append(int(part))
    if len(ids) > 10 or len(set(ids)) != len(ids):
        raise ValueError(Constants.data_no_match)
    return ids


def appointment_length(artist, package_id: int = None, addon_ids: list = None, location_type_id: int = None) -> tuple:
    """(duration_minutes, travel_before, return_buffer, is_home) for an appointment, computed the way booking creation
    computes it: the package's length plus the chosen add-ons, with travel buffers only for a Home Visit. With no package the
    length is one grid step, so the list shows every time an appointment could start at all."""
    duration = Configurations.slot_interval_minutes
    if package_id:
        package = PricingPackage.objects.filter(package_id=package_id, artist_id=artist.artist_id).first()
        if not package:
            raise ValueError(Constants.data_no_match)
        if not package.is_active:
            raise ValueError(Constants.package_unavailable)
        addon_ids = addon_ids or []
        addons = list(PackageAddOn.objects.filter(
            addon_id__in=addon_ids, artist_id=artist.artist_id, is_active=True, packages=package,
        ).distinct()) if addon_ids else []
        if len(addons) != len(set(addon_ids)):
            raise ValueError(Constants.addon_not_available)
        duration = package.duration_minutes + sum(addon.duration_minutes for addon in addons)
    elif addon_ids:
        raise ValueError(Constants.data_no_match)
    location_name = None
    if location_type_id:
        location_name = LocationType.objects.filter(location_type_id=location_type_id).values_list('name', flat=True).first()
        if location_name is None:
            raise ValueError(Constants.data_no_match)
    travel_before, return_buffer = buffers_for(location_name, artist)
    return duration, travel_before, return_buffer, location_name == LocationType.HOME_VISIT


def day_availability(artist, booking_date, package_id: int = None, addon_ids: list = None, location_type_id: int = None) -> dict:
    """The one answer to "when is this artist free on this day", used by the customer app and the artist app alike. The
    window, booked ranges and buffers are what the apps have always been given; availableSlots is the server's own list
    of bookable start times, so neither app has to work it out (and they can never disagree)."""
    day_blocks = ArtistAvailabilityBlock.objects.filter(artist_id=artist.artist_id, block_date=booking_date)
    is_blocked = day_blocks.filter(start_time__isnull=True).exists()
    schedule = ArtistAvailabilitySchedule.objects.filter(
        artist_id=artist.artist_id, day_of_week=booking_date.weekday(), is_active=True,
    ).values('start_time', 'end_time', 'location_type_id').first()
    booked_ranges = Booking.get_booked_ranges(artist_id=artist.artist_id, booking_date=booking_date)

    duration, travel_before, return_buffer, is_home = appointment_length(artist, package_id, addon_ids, location_type_id)
    now = timezone.now()
    slots = available_slots(artist.artist_id, booking_date, duration, travel_before, return_buffer, is_home=is_home, now=now)
    return {
        'artistId': artist.artist_id,
        'bookingDate': booking_date,
        'dayOfWeek': booking_date.weekday(),
        'isBlocked': is_blocked,
        'workingWindow': (
            {'startTime': schedule['start_time'], 'endTime': schedule['end_time'], 'locationTypeId': schedule['location_type_id']}
            if schedule else None
        ),
        'bookedRanges': [{'startTime': r['start_time'], 'endTime': r['end_time']} for r in booked_ranges],
        # The stretches the artist is out for: each booking widened by its travel and return buffers, except that
        # back-to-back Home Visits form one chain with travel only before the first and return only after the last. A
        # new appointment must stay clear of these (availableSlots already does).
        'blockedRanges': [
            {'startTime': r['start_time'], 'endTime': r['end_time']}
            for r in Booking.get_blocked_ranges(artist_id=artist.artist_id, booking_date=booking_date)
        ] + [
            {'startTime': b['start_time'], 'endTime': b['end_time']}
            for b in day_blocks.filter(start_time__isnull=False).values('start_time', 'end_time')
        ],
        'bufferBeforeMinutes': artist.travel_time_before_minutes,
        'bufferAfterMinutes': artist.return_buffer_minutes,
        'slotIntervalMinutes': Configurations.slot_interval_minutes,
        'durationMinutes': duration,
        'availableSlots': [{'startTime': start, 'endTime': end} for start, end in slots],
        'serverTime': now,
    }
