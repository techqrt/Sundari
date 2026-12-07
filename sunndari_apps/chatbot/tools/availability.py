from datetime import date, datetime, timedelta, timezone

from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.chatbot.tools import Tool, ToolResult
from sunndari_apps.chatbot.tools.helpers import call_view, request_with
from sunndari_apps.chatbot.tools.validation import ToolError
from sunndari_apps.customers.dataclasses.request.get.check_availability import CheckAvailabilityRequest
from sunndari_apps.customers.views.check_availability import CheckAvailabilityView

INDIA = timezone(timedelta(hours=5, minutes=30))
MAX_SLOTS = 12


def india_today() -> date:
    return datetime.now(INDIA).date()


def _schema() -> dict:
    return {'type': 'object', 'required': ['artist_id', 'date'], 'properties': {
        'artist_id': {'type': 'integer', 'minimum': 1},
        'date': {'type': 'string', 'maxLength': 10, 'description': 'The day to check as YYYY-MM-DD, today or later (resolve words like "tomorrow" from today\'s date).'},
        'package_id': {'type': 'integer', 'minimum': 1, 'description': 'Optional package, so the times fit that package\'s length.'},
    }}


def check_availability(ctx, args) -> ToolResult:
    try:
        day = date.fromisoformat(args['date'])
    except ValueError:
        raise ToolError('date must look like 2026-12-25.')
    today = india_today()
    if day < today:
        raise ToolError(f'That day has passed. Today is {today.isoformat()}.')
    if day > today + timedelta(days=365):
        raise ToolError('Bookings can only be checked up to a year ahead.')
    request = request_with(CheckAvailabilityRequest(artist_id=args['artist_id'], booking_date=day, package_id=args.get('package_id')), ctx)
    data = call_view(CheckAvailabilityView().get_extract, request)
    name = ArtistProfile.objects.filter(artist_id=args['artist_id']).values_list('display_name', 'user__name').first()
    artist_name = (name[0] or name[1]) if name else None
    slots = [slot['startTime'].strftime('%H:%M') for slot in data['availableSlots']]
    window = data.get('workingWindow')
    result = {
        'artistId': args['artist_id'], 'name': artist_name, 'date': day.isoformat(), 'worksThisDay': window is not None and not data['isBlocked'],
        'workingHours': f"{window['startTime'].strftime('%H:%M')} to {window['endTime'].strftime('%H:%M')}" if window else None,
        'isBlockedByArtist': data['isBlocked'], 'freeStartTimes': slots[:MAX_SLOTS], 'freeStartTimeCount': len(slots),
    }
    if not slots:
        result['note'] = 'No free start times that day. Say so and offer to check another day.'
    card = {'type': 'availability', 'artistId': args['artist_id'], 'name': artist_name, 'date': day.isoformat(), 'slots': slots[:MAX_SLOTS],
            'slotCount': len(slots)}
    return ToolResult(data=result, card=card, state={'currentArtistId': args['artist_id']},
                      actions=[{'type': 'open_artist', 'artistId': args['artist_id']}])


TOOLS = [Tool('check_availability', 'Check which start times an artist has free on one day. Use the real answer; never guess availability.', _schema, check_availability)]
