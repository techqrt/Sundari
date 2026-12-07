"""What a signed-in artist may ask about their OWN account: their go-live status, packages, portfolio review and bookings. The person is whoever
the token says (no tool accepts an artist or a user), nothing can be changed, and only a short allow-list of fields is passed on: never bank
details (only whether a payout account and an ID document exist, and their verification status), documents or customers' details."""
from types import SimpleNamespace

from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.artists.models.document import ArtistDocument
from sunndari_apps.artists.models.package_inclusion import PackageInclusion
from sunndari_apps.artists.models.payout_account import ArtistPayoutAccount
from sunndari_apps.artists.models.portfolio import Portfolio
from sunndari_apps.artists.models.pricing_package import PricingPackage
from sunndari_apps.artists.views.booking import ArtistBookingView
from sunndari_apps.artists.views.onboarding import STEP_LABELS, ArtistOnboardingView
from sunndari_apps.artists.views.registration_payment import ArtistRegistrationPaymentView
from sunndari_apps.artists.dataclasses.request.get.get_booking import GetArtistBookingRequest
from sunndari_apps.artists.dataclasses.request.get.get_onboarding_status import GetOnboardingStatusRequest
from sunndari_apps.chatbot.tools import Tool, ToolResult
from sunndari_apps.chatbot.tools.artists import _media_url
from sunndari_apps.chatbot.tools.availability import india_today
from sunndari_apps.chatbot.tools.helpers import call_view, clip, number, request_with
from sunndari_apps.chatbot.tools.validation import ToolError
from sunndari_apps.common.dataclasses.request.get_all import GetAll
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.core.models.location_type import LocationType
from sunndari_apps.core.models.service_sub_category import ServiceSubCategory

CURRENCY = 'INR'
ACTIVE_BOOKING = ('pending', 'confirmed', 'in_progress')
MAX_BOOKINGS = 5
MAX_ITEMS = 12


def _profile(ctx) -> ArtistProfile:
    profile = ArtistProfile.objects.select_related('approval_status').filter(user_id=ctx.user_id).first()
    if profile is None:
        raise ToolError('This account has no artist profile.')
    return profile


def _empty_schema() -> dict:
    return {'type': 'object', 'properties': {}}


# ── get_my_account_status ────────────────────────────────────────────────────────────────────────────────────────

def get_my_account_status(ctx, args) -> ToolResult:
    profile = _profile(ctx)
    onboarding = call_view(ArtistOnboardingView().get_status_extract, request_with(GetOnboardingStatusRequest(), ctx))
    fee = call_view(ArtistRegistrationPaymentView().get_fee_extract, request_with(SimpleNamespace(), ctx))
    steps = onboarding['steps']
    feedback = onboarding.get('latestFeedback') or {}
    document = ArtistDocument.objects.filter(artist_id=profile.artist_id, document_type='id_proof').values(
        'verification_status__name', 'rejection_reason').first()
    payout = ArtistPayoutAccount.objects.filter(artist_id=profile.artist_id).values_list('verification_status__name', flat=True).first()
    has_payout = ArtistPayoutAccount.objects.filter(artist_id=profile.artist_id).exists()
    data = {
        'profileStatus': onboarding['status'],           # not_started | in_progress | submitted | approved | rejected | suspended
        'stepsDone': [label for key, label in STEP_LABELS.items() if steps.get(key)],
        'stepsMissing': [label for key, label in STEP_LABELS.items() if not steps.get(key)],
        'adminMessage': clip(feedback.get('message') or profile.rejection_reason, 250) or None,
        'registrationFee': {'amount': number(fee['feeAmount']), 'currency': fee['currency'], 'paid': fee['paid'], 'waived': fee['exempt'],
                            'stillToPay': fee['registrationRequired']},
        'bookings': {'switchedOn': profile.is_accepting_bookings, 'switchedOffByAdmin': profile.accepting_locked_by_admin,
                     'whyCustomersCannotBookYou': ArtistProfile.accept_block_reason(profile.artist_id),
                     'visibleToCustomers': ArtistProfile.is_public(profile.artist_id)},
        'idDocument': {'uploaded': document is not None, 'verification': (document or {}).get('verification_status__name'),
                       'adminNote': clip((document or {}).get('rejection_reason'), 150) or None},
        'payoutAccount': {'added': has_payout, 'verification': payout},
        'commissionRatePercent': number(profile.commission_rate),
        'rating': {'average': number(profile.avg_rating), 'reviews': profile.total_reviews},
    }
    return ToolResult(data=data, card={'type': 'account_status', **data})


# ── get_my_packages ──────────────────────────────────────────────────────────────────────────────────────────────

def get_my_packages(ctx, args) -> ToolResult:
    profile = _profile(ctx)
    rows = PricingPackage.get_all(artist_id=profile.artist_id, sort_by='package_id')
    inclusions = PackageInclusion.get_for_packages([row['package_id'] for row in rows])
    services = dict(ServiceSubCategory.objects.filter(
        sub_category_id__in={row['sub_category_id'] for row in rows}).values_list('sub_category_id', 'name'))
    packages = [{
        'packageId': row['package_id'], 'name': clip(row['name'], 80), 'service': services.get(row['sub_category_id']), 'price': number(row['price']),
        'durationMinutes': row['duration_minutes'], 'makeupType': clip(row.get('makeup_type'), 60) or None,
        'brands': [clip(b, 40) for b in (row.get('brands') or [])][:6], 'active': row['is_active'],
        'includes': [clip(i['inclusion_text'], 80) for i in inclusions.get(row['package_id'], [])][:6],
    } for row in rows]
    data = {'currency': CURRENCY, 'packages': packages, 'activeCount': sum(1 for p in packages if p['active'])}
    if not packages:
        data['note'] = 'The artist has not added any package yet.'
    return ToolResult(data=data, card={'type': 'my_packages', 'currency': CURRENCY, 'items': packages} if packages else None)


# ── get_my_portfolio ─────────────────────────────────────────────────────────────────────────────────────────────

def get_my_portfolio(ctx, args) -> ToolResult:
    profile = _profile(ctx)
    names = dict(ApprovalStatus.objects.values_list('status_id', 'name'))
    rows = Portfolio.get_all(artist_id=profile.artist_id, include_work_samples=False)
    items, counts = [], {'approved': 0, 'pending': 0, 'rejected': 0, 'other': 0}
    for row in rows:
        review = names.get(row['approval_status_id'], 'pending')
        counts[review if review in counts else 'other'] += 1
        items.append({
            'portfolioId': row['portfolio_id'], 'mediaType': row['media_type'], 'caption': clip(row.get('caption'), 80) or None, 'review': review,
            'processing': row['processing_status'], 'active': row['is_active'],
            'shownToCustomers': review == 'approved' and row['is_active'] and row['processing_status'] == 'ready',
        })
    data = {'counts': counts, 'items': items[:MAX_ITEMS], 'total': len(items)}
    if counts['rejected']:
        data['note'] = 'A rejected item is not shown to customers. No reason is recorded with it: suggest contacting support.'
    if not items:
        data['note'] = 'The artist has no portfolio items yet.'
    card_items = [{**item, 'fileUrl': _media_url('file', row.get('file'), ctx), 'posterUrl': _media_url('poster', row.get('poster'), ctx)}
                  for item, row in zip(items[:MAX_ITEMS], rows)]
    return ToolResult(data=data, card={'type': 'my_portfolio', 'counts': counts, 'items': card_items} if items else None)


# ── bookings ─────────────────────────────────────────────────────────────────────────────────────────────────────

def _booking(row: dict, package_names: dict, status_names: dict, modes: dict) -> dict:
    summary = row.get('paymentSummary') or {}
    return {
        'bookingId': row['bookingId'], 'date': row.get('bookingDate'), 'startTime': row.get('startTime'), 'endTime': row.get('endTime'),
        'status': row.get('statusLabel'), 'statusName': status_names.get(row.get('statusId')), 'paymentStatus': row.get('paymentStatus'),
        'package': package_names.get(row.get('packageId')), 'serviceMode': modes.get(row.get('locationTypeId')),
        'bookingTotal': number(row.get('totalAmount')), 'sundariCommission': number(row.get('platformFee')), 'yourEarning': number(row.get('netAmount')),
        'paymentPlan': summary.get('paymentOption'), 'stillToCollect': number(summary.get('balanceDue')), 'currency': CURRENCY,
    }


def _lookups(rows) -> tuple:
    package_names = dict(PricingPackage.objects.filter(package_id__in={r.get('packageId') for r in rows}).values_list('package_id', 'name'))
    return package_names, dict(BookingStatus.objects.values_list('status_id', 'name')), dict(LocationType.objects.values_list('location_type_id', 'name'))


def _bookings_schema() -> dict:
    return {'type': 'object', 'properties': {'scope': {
        'type': 'string', 'enum': ['upcoming', 'recent'],
        'description': 'upcoming (default): active bookings from today on, soonest first. recent: the latest five whatever their status.'}}}


def get_my_bookings(ctx, args) -> ToolResult:
    request = request_with(GetAll(values='', page_num=1, limit=50, sort_by='bookingDate', sort_order='desc', filter_key='', filter_value='',
                                  search_key='', from_date='', to_date=''), ctx)
    rows = call_view(ArtistBookingView().get_all_extract, request)['data']
    package_names, status_names, modes = _lookups(rows)
    bookings = [_booking(row, package_names, status_names, modes) for row in rows]
    if args.get('scope', 'upcoming') == 'upcoming':
        today = india_today().isoformat()
        bookings = sorted((b for b in bookings if b['statusName'] in ACTIVE_BOOKING and str(b['date']) >= today),
                          key=lambda b: (str(b['date']), str(b['startTime'])))
    shown = bookings[:MAX_BOOKINGS]
    data = {'bookings': shown, 'shown': len(shown), 'moreAvailable': len(bookings) > len(shown)}
    if not shown:
        data['note'] = 'No such bookings.'
    return ToolResult(data=data, card={'type': 'my_bookings', 'items': shown} if shown else None,
                      state={'bookingIds': [b['bookingId'] for b in shown]} if shown else {})


def get_my_booking(ctx, args) -> ToolResult:
    row = call_view(ArtistBookingView().get_extract, request_with(GetArtistBookingRequest(booking_id=args['booking_id']), ctx))
    booking = _booking(row, *_lookups([row]))
    return ToolResult(data=booking, card={'type': 'my_bookings', 'items': [booking]})


TOOLS = [
    Tool('get_my_account_status', "The signed-in artist's own account: profile review status, what is still missing, registration fee, whether bookings are on and visible "
         'to customers (and why not), ID document and payout account status (never bank details), commission rate and rating.', _empty_schema, get_my_account_status),
    Tool('get_my_packages', "The signed-in artist's own packages with price, duration and whether each is active.", _empty_schema, get_my_packages),
    Tool('get_my_portfolio', "The signed-in artist's own portfolio items with their review status (pending, approved or rejected) and whether customers see each.",
         _empty_schema, get_my_portfolio),
    Tool('get_my_bookings', "The signed-in artist's own bookings: upcoming ones or the most recent, with the booking total, Sundari's commission and what the artist earns.",
         _bookings_schema, get_my_bookings),
    Tool('get_my_booking', "One of the signed-in artist's own bookings by id. Another artist's booking is refused.",
         lambda: {'type': 'object', 'required': ['booking_id'], 'properties': {'booking_id': {'type': 'integer', 'minimum': 1}}}, get_my_booking),
]
