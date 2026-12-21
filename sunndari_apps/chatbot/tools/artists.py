"""Finding artists and reading what is on an artist's public page. Both go through the customer app's own views, so only artists a
customer may see, and only approved portfolio items, ever come back."""
from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models.service_area import ArtistServiceArea
from sunndari_apps.artists.models.portfolio import Portfolio
from sunndari_apps.common.uploads import absolute_file_url
from sunndari_apps.chatbot.tools import Tool, ToolResult
from sunndari_apps.chatbot.tools.helpers import call_view, clip, number, request_with
from sunndari_apps.chatbot.tools.validation import ToolError
from sunndari_apps.core.models.service_category import ServiceCategory
from sunndari_apps.core.models.service_sub_category import ServiceSubCategory
from sunndari_apps.customers.dataclasses.request.get.get_artist_detail import ArtistDetailRequest
from sunndari_apps.customers.dataclasses.request.get.search_artist import SearchArtistRequest
from sunndari_apps.customers.views.get_artist_detail import ArtistDetailView
from sunndari_apps.customers.views.search_artist import SearchArtistView

CURRENCY = 'INR'


def _valid_names(model, **live) -> list:
    return list(model.objects.filter(**live).order_by('name').values_list('name', flat=True).distinct()[:60])


# ── search_artists ───────────────────────────────────────────────────────────────────────────────────────────────

def _search_schema() -> dict:
    return {'type': 'object', 'properties': {
        'city': {'type': 'string', 'maxLength': 100, 'description': 'A city the person named, written in English letters even if they wrote it in another script. A named city wins over use_my_city. Leave it out for "my city" or "near me".'},
        'use_my_city': {'type': 'boolean', 'description': 'Set true when the person says "my city", "near me", "around me", "my area" or the same in another language and did not name a city. The system then searches the customer\'s own city; you never type it.'},
        'service': {'type': 'string', 'maxLength': 150, 'description': 'Exact name of a service or makeup type, e.g. "HD Makeup". If unsure of the name, ask for it without this and read the valid names from the error.'},
        'category': {'type': 'string', 'maxLength': 100, 'description': 'Exact name of a service category.'},
        'keyword': {'type': 'string', 'maxLength': 100, 'description': 'A word to look for in the artist name or bio.'},
        'min_price': {'type': 'number', 'minimum': 0, 'maximum': 1000000, 'description': 'Lowest starting price in rupees.'},
        'max_price': {'type': 'number', 'minimum': 0, 'maximum': 1000000, 'description': 'Highest starting price in rupees (a budget).'},
        'min_rating': {'type': 'number', 'minimum': 0, 'maximum': 5, 'description': 'Lowest average rating, 0 to 5.'},
        'sort_by': {'type': 'string', 'enum': ['rating', 'price', 'experience'], 'description': 'Default rating. price sorts by starting price.'},
        'sort_order': {'type': 'string', 'enum': ['asc', 'desc'], 'description': 'Default desc. Use asc with price for the cheapest first.'},
    }}


def _nothing_found(city) -> str:
    """What the model is told when a search finds no one: which city was searched, and what to offer first. The city is only changed
    by the person, never by the assistant on its own."""
    if not city:
        return 'No artists match these filters. Say so, and offer to loosen one (service, budget or rating).'
    served = ArtistServiceArea.objects.filter(is_active=True, city__iexact=city).exists()
    reason = '' if served else f' No artist has {city} as a service area yet, so say Sundari has no artists there yet.'
    return (f'No artists match these filters in {city}.{reason} Say so naming {city}. Offer first to loosen the budget, rating or service; '
            f'suggest a different city only after that, and only as a question: never search another city on your own.')


def search_artists(ctx, args) -> ToolResult:
    service, category = args.get('service'), args.get('category')
    live = ServiceSubCategory.live_filter()
    if service and not ServiceSubCategory.live_ids_named(service):
        raise ToolError(f'There is no service called "{service}". Valid service names: {", ".join(_valid_names(ServiceSubCategory, **live))}.')
    if category and not ServiceCategory.live_ids_named(category):
        raise ToolError(f'There is no category called "{category}". Valid category names: {", ".join(_valid_names(ServiceCategory, is_active=True))}.')
    city = args.get('city')                                  # a city the person named wins over "my city"
    my_city = city is None and bool(args.get('use_my_city'))
    if my_city:
        if ctx.location is None:
            raise ToolError(f'The customer\'s city is not known, so do not search. Ask them, in their language: "{Constants.chatbot_location_needed}"')
        city = ctx.location.city
    request = request_with(SearchArtistRequest(
        page_num=1, limit=Configurations.chatbot_search_results, sort_by=args.get('sort_by', 'rating'), sort_order=args.get('sort_order', 'desc'),
        search_key=args.get('keyword', ''), city=city, category_name=category, sub_category_name=service,
        min_price=args.get('min_price'), max_price=args.get('max_price'), min_rating=args.get('min_rating'),
    ), ctx)
    rows = call_view(SearchArtistView().search_extract, request)['data']
    artists = [{
        'artistId': row['artistId'], 'name': row.get('name'), 'city': row.get('city'), 'avgRating': number(row.get('avgRating')),
        'totalReviews': row.get('totalReviews'), 'startingPrice': number(row.get('startingPrice')),
        'yearsExperience': row.get('yearsExperience'), 'experienceRange': row.get('experienceRange'),
    } for row in rows]
    # What is remembered for the follow-up. A named city is kept by name. "My city" is kept as that fact, never as the city it happened to be:
    # the customer may have moved by the next message, and the model must ask for their city again, not repeat an old one.
    filters = {key: value for key, value in {'city': None if my_city else city, 'useMyCity': True if my_city else None, 'service': service, 'category': category,
                                             'maxPrice': args.get('max_price'), 'minRating': args.get('min_rating')}.items() if value is not None}
    # The model is shown each artist's profile city as registeredCity, never as "city": an artist registered in one city serves the searched one
    # too (that is why they are listed), and a plain "city" made the model say an artist was in a place the customer is not. The app's card keeps city.
    for_model = [{**{k: v for k, v in artist.items() if k != 'city'}, 'registeredCity': artist['city']} for artist in artists]
    data = {'currency': CURRENCY, 'artists': for_model, 'shown': len(artists)}
    if city:
        data['searchedCity'] = city
    if artists and city:
        data['note'] = (f'Every artist listed serves {city}. registeredCity is only where they signed up, not where the customer is or where they work: '
                        f'never name it as the customer\'s city or as a reason there are no artists in {city}.')
    if not artists:
        data['note'] = _nothing_found(city)
    return ToolResult(
        data=data, card={'type': 'artist_list', 'currency': CURRENCY, 'items': artists} if artists else None,
        state={'lastSearch': filters, 'artistIds': [a['artistId'] for a in artists]} if artists else {'lastSearch': filters},
    )


# ── get_artist ───────────────────────────────────────────────────────────────────────────────────────────────────

def _artist_schema() -> dict:
    return {'type': 'object', 'required': ['artist_id'], 'properties': {
        'artist_id': {'type': 'integer', 'minimum': 1, 'description': 'The artist id, from an earlier search or the remembered context.'},
        'focus': {'type': 'string', 'enum': ['overview', 'packages', 'portfolio'],
                  'description': 'overview (default): about the artist, services, brands, areas. packages: every package with price and what it includes. portfolio: the approved work photos and videos.'},
    }}


def _name(profile: dict) -> str:
    return profile.get('displayName') or 'This artist'


def _package(package: dict, inclusions: int = 8) -> dict:
    return {
        'packageId': package['packageId'], 'name': clip(package.get('name'), 80), 'price': number(package.get('price')),
        'durationMinutes': package.get('durationMinutes'), 'makeupType': clip(package.get('makeupType'), 60) or None,
        'brands': [clip(b, 40) for b in (package.get('brands') or [])][:6],
        'description': clip(package.get('description'), 150) or None,
        'includes': [clip(i.get('inclusionText'), 80) for i in (package.get('inclusions') or [])][:inclusions],
        'photoUrl': package.get('photoUrl'),
    }


def _media_url(field_name: str, value, ctx):
    """A usable link for a portfolio file. The artist page returns the stored path as it is ("portfolios/..."), unlike package and
    profile photos, so it is made absolute here (a link that already is one is kept)."""
    if not value:
        return None
    if str(value).startswith(('http://', 'https://')):
        return value
    return absolute_file_url(Portfolio._meta.get_field(field_name), str(value).lstrip('/').removeprefix('media/'), ctx.present_url)


def _fetch(ctx, artist_id: int) -> dict:
    request = request_with(ArtistDetailRequest(artist_id=artist_id, record_view=False), ctx)
    return call_view(ArtistDetailView().get_extract, request)


def get_artist(ctx, args) -> ToolResult:
    artist_id, focus = args['artist_id'], args.get('focus', 'overview')
    detail = _fetch(ctx, artist_id)
    profile = detail['profile']
    name = _name(profile)
    packages = [_package(p) for p in detail['packages']]
    shown_artist = {'artistId': artist_id, 'name': name, 'city': profile.get('city'), 'avgRating': number(profile.get('avgRating')),
                    'totalReviews': profile.get('totalReviews')}
    state = {'currentArtistId': artist_id}
    actions = [{'type': 'open_artist', 'artistId': artist_id}]
    if focus == 'packages':
        data = {'currency': CURRENCY, 'artistId': artist_id, 'name': name, 'packages': [{k: v for k, v in p.items() if k != 'photoUrl'} for p in packages]}
        if not packages:
            data['note'] = 'This artist has no bookable packages right now.'
        return ToolResult(data=data, card={'type': 'package_list', 'currency': CURRENCY, 'artist': shown_artist, 'items': packages} if packages else None,
                          state=state, actions=actions)
    if focus == 'portfolio':
        items = [{'portfolioId': p['portfolioId'], 'mediaType': p.get('mediaType'), 'caption': clip(p.get('caption'), 100) or None,
                  'fileUrl': _media_url('file', p.get('fileUrl'), ctx), 'posterUrl': _media_url('poster', p.get('posterUrl'), ctx)}
                 for p in detail['portfolio']]
        data = {'artistId': artist_id, 'name': name, 'approvedItems': len(items), 'captions': [i['caption'] for i in items if i['caption']][:6]}
        if not items:
            data['note'] = 'This artist has no approved portfolio items to show yet.'
        return ToolResult(data=data, card={'type': 'portfolio', 'artist': shown_artist, 'items': items} if items else None, state=state, actions=actions)
    overview = {
        'artistId': artist_id, 'name': name, 'city': profile.get('city'), 'about': clip(profile.get('bio'), 300) or None,
        'yearsExperience': profile.get('yearsExperience'), 'experienceRange': profile.get('experienceRange'),
        'avgRating': number(profile.get('avgRating')), 'totalReviews': profile.get('totalReviews'),
        'workAs': profile.get('profileTypes'), 'makeupTypes': detail.get('makeupType') or [], 'brands': detail.get('brands') or [],
        'specialities': [s['name'] for s in detail.get('specialities') or []],
        'serviceAreas': [a['city'] for a in detail.get('serviceAreas') or []],
        'services': len(detail.get('services') or []), 'packageCount': len(packages),
        'startingPrice': min((p['price'] for p in packages if p['price'] is not None), default=None), 'currency': CURRENCY,
        'approvedPortfolioItems': len(detail['portfolio']),
    }
    return ToolResult(data=overview, card={'type': 'artist_details', 'currency': CURRENCY, 'artist': {**shown_artist, **{
        'about': overview['about'], 'yearsExperience': overview['yearsExperience'], 'experienceRange': overview['experienceRange'],
        'makeupTypes': overview['makeupTypes'], 'brands': overview['brands'], 'specialities': overview['specialities'],
        'serviceAreas': overview['serviceAreas'], 'startingPrice': overview['startingPrice'], 'packageCount': overview['packageCount']}}},
        state=state, actions=actions)


# ── compare_packages ─────────────────────────────────────────────────────────────────────────────────────────────

def _compare_schema() -> dict:
    return {'type': 'object', 'required': ['artist_ids'], 'properties': {
        'artist_ids': {'type': 'array', 'minItems': 2, 'maxItems': 4, 'items': {'type': 'integer', 'minimum': 1},
                       'description': 'Two to four artist ids to compare. Prices are compared by the system, not by you.'},
    }}


def compare_packages(ctx, args) -> ToolResult:
    rows, skipped = [], []
    for artist_id in args['artist_ids']:
        try:
            detail = _fetch(ctx, artist_id)
        except ToolError:
            skipped.append(artist_id)                  # not visible to customers (or gone): left out, said so
            continue
        profile = detail['profile']
        packages = [_package(p, inclusions=4) for p in detail['packages']]
        prices = [p['price'] for p in packages if p['price'] is not None]
        rows.append({'artistId': artist_id, 'name': _name(profile), 'city': profile.get('city'), 'avgRating': number(profile.get('avgRating')),
                     'lowestPrice': min(prices, default=None), 'highestPrice': max(prices, default=None), 'packages': packages})
    if not rows:
        raise ToolError('None of these artists can be shown. Search again.')
    priced = [r for r in rows if r['lowestPrice'] is not None]
    cheapest = min(priced, key=lambda r: r['lowestPrice'])['artistId'] if priced else None
    data = {'currency': CURRENCY, 'cheapestArtistId': cheapest, 'artists': [{**r, 'packages': [{k: v for k, v in p.items() if k != 'photoUrl'} for p in r['packages']]} for r in rows]}
    if skipped:
        data['notShown'] = skipped
    card = {'type': 'comparison', 'currency': CURRENCY, 'cheapestArtistId': cheapest,
            'items': [{**r, 'packages': [{k: v for k, v in p.items() if k in ('packageId', 'name', 'price', 'durationMinutes', 'makeupType')} for p in r['packages']]} for r in rows]}
    return ToolResult(data=data, card=card, state={'artistIds': [r['artistId'] for r in rows]})


TOOLS = [
    Tool('search_artists', 'Find artists customers can book, filtered by city, service or makeup type, budget and rating. Returns up to five.', _search_schema, search_artists),
    Tool('get_artist', 'Get one artist: an overview, their packages with prices and what is included, or their approved portfolio.', _artist_schema, get_artist),
    Tool('compare_packages', 'Compare the packages and prices of two to four artists. The system works out the lowest and the cheapest artist.', _compare_schema, compare_packages),
]
