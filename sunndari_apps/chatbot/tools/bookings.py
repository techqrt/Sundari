"""The signed-in customer's own bookings. The person is whoever the token says: no tool accepts a user, and the views themselves
refuse a booking that is not the customer's. Only a short allow-list of fields is ever passed on (no address, notes, codes or PINs)."""
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.chatbot.tools import Tool, ToolResult
from sunndari_apps.chatbot.tools.helpers import call_view, number, request_with
from sunndari_apps.common.dataclasses.request.get_all import GetAll
from sunndari_apps.customers.dataclasses.request.get.get_booking import GetBookingRequest
from sunndari_apps.customers.views.booking import BookingView

MAX_BOOKINGS = 5


def _names(artist_ids) -> dict:
    rows = ArtistProfile.objects.filter(artist_id__in=set(artist_ids)).values_list('artist_id', 'display_name', 'user__name')
    return {artist_id: display or user for artist_id, display, user in rows}


def _booking(row: dict, names: dict) -> dict:
    summary = row.get('paymentSummary') or {}
    return {
        'bookingId': row['bookingId'], 'artistId': row['artistId'], 'artistName': names.get(row['artistId']),
        'date': row.get('bookingDate'), 'startTime': row.get('startTime'), 'endTime': row.get('endTime'),
        'status': row.get('statusLabel'), 'paymentStatus': row.get('paymentStatus'),
        'amountToPay': number(row.get('totalAmount')), 'stillToPay': number(summary.get('balanceDue')),
        'originalAmount': number(row.get('originalAmount')), 'promoCode': row.get('promoCode'), 'currency': 'INR',
    }


def get_my_bookings(ctx, args) -> ToolResult:
    request = request_with(GetAll(values='', page_num=1, limit=MAX_BOOKINGS, sort_by='bookingDate', sort_order='desc', filter_key='',
                                  filter_value='', search_key='', from_date='', to_date=''), ctx)
    rows = call_view(BookingView().get_all_extract, request)['data']
    names = _names(row['artistId'] for row in rows)
    bookings = [_booking(row, names) for row in rows]
    data = {'bookings': bookings, 'shown': len(bookings)}
    if not bookings:
        data['note'] = 'The person has no bookings yet.'
    return ToolResult(data=data, card={'type': 'booking_list', 'items': bookings} if bookings else None,
                      actions=[{'type': 'open_booking', 'bookingId': bookings[0]['bookingId']}] if len(bookings) == 1 else [])


def get_booking(ctx, args) -> ToolResult:
    request = request_with(GetBookingRequest(booking_id=args['booking_id']), ctx)
    row = call_view(BookingView().get_extract, request)
    booking = _booking(row, _names([row['artistId']]))
    return ToolResult(data=booking, card={'type': 'booking_list', 'items': [booking]},
                      actions=[{'type': 'open_booking', 'bookingId': booking['bookingId']}])


TOOLS = [
    Tool('get_my_bookings', "List the signed-in customer's own latest bookings (up to five) with status and payment.",
         lambda: {'type': 'object', 'properties': {}}, get_my_bookings),
    Tool('get_booking', "Get one of the signed-in customer's own bookings by its id. Another person's booking is refused.",
         lambda: {'type': 'object', 'required': ['booking_id'], 'properties': {'booking_id': {'type': 'integer', 'minimum': 1}}}, get_booking),
]
