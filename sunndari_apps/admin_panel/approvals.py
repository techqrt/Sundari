"""One list of everything an admin has to approve (and, on request, what was decided), read from the tables that already hold it. Nothing is
stored here: each source's own status field stays the only record of a decision, and a source is shown only to staff who may view its model.

A source is a type: its model, the date it was submitted, which field holds its status, what "pending" means for it (each workflow's own, the
same as the admin screen or API that decides it), where to search, and how to describe one row. The list can be narrowed by type, status
(Pending by default; Approved, Rejected, All), submitted date and a search for an artist (name or phone), a record's own text, or its ID."""
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable
from urllib.parse import urlencode

from django.db.models import Count, Q
from django.db.models.functions import Coalesce
from django.urls import reverse

from sunndari_apps.artists.models import ArtistDocument, ArtistProfile, BrandRequest, Portfolio

PER_PAGE = 25
STATUSES = ('pending', 'approved', 'rejected', 'all')
DEFAULT_STATUS = 'pending'
DECIDED = ('approved', 'rejected')
ARTIST_SEARCH = ('artist__display_name', 'artist__user__name', 'artist__user__phone_number')


@dataclass(frozen=True)
class ApprovalRow:
    type_key: str
    type_label: str
    record_id: int
    artist_name: str
    title: str
    submitted_at: datetime
    status: str
    detail_url: str


@dataclass(frozen=True)
class Filters:
    type_key: str = ''
    status: str = DEFAULT_STATUS
    q: str = ''
    date_from: date = None
    date_to: date = None
    notes: tuple = field(default=(), compare=False)         # what was ignored, shown to the admin

    def query(self, page: int = None) -> str:
        """The filters as a query string, without whatever is at its default: it keeps the filters through paging and after a decision."""
        pairs = [('type', self.type_key), ('status', self.status if self.status != DEFAULT_STATUS else ''), ('q', self.q),
                 ('date_from', self.date_from.isoformat() if self.date_from else ''), ('date_to', self.date_to.isoformat() if self.date_to else ''),
                 ('page', page if page and page > 1 else '')]
        return urlencode([(key, value) for key, value in pairs if value != ''])


def _date(raw: str, label: str, notes: list):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        notes.append(f'"{raw}" is not a date (use YYYY-MM-DD), so the {label} date was ignored.')
        return None


def parse_filters(data) -> Filters:
    """Reads the filters from a query string or a form (anything with .get). Unknown values fall back to the default instead of failing."""
    notes = []
    type_key = (data.get('type') or '').strip()
    if type_key and type_key not in {source.key for source in SOURCES}:
        notes.append(f'"{type_key}" is not a type of request, so all types are shown.')
        type_key = ''
    status = (data.get('status') or DEFAULT_STATUS).strip()
    if status not in STATUSES:
        notes.append(f'"{status}" is not a status, so Pending is shown.')
        status = DEFAULT_STATUS
    date_from, date_to = _date((data.get('date_from') or '').strip(), 'from', notes), _date((data.get('date_to') or '').strip(), 'to', notes)
    if date_from and date_to and date_from > date_to:
        notes.append('The "from" date is after the "to" date, so both dates were ignored.')
        date_from = date_to = None
    return Filters(type_key, status, (data.get('q') or '').strip()[:100], date_from, date_to, tuple(notes))


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    model: type
    permission: str                    # the Django permission needed to see this type
    date_field: str                    # the column that says when it was submitted
    status_field: str                  # the lookup that gives the status name
    base: Callable                     # () -> every row of the type, with what a row needs already joined
    pending_only: Callable             # (queryset of pending-status rows) -> only those really waiting
    search: tuple                      # the lookups an artist's name, a phone number or a record's own text can match
    row: Callable                      # (object) -> ApprovalRow

    def pending(self):
        return self.pending_only(self.base().filter(**{self.status_field: 'pending'}))

    def for_status(self, status: str):
        if status == 'pending':
            return self.pending()
        if status in DECIDED:
            return self.base().filter(**{self.status_field: status})
        return self.base().filter(Q(**{f'{self.status_field}__in': DECIDED}) | Q(pk__in=self.pending().values('pk')))

    def counts(self) -> dict:
        """How many records of this type are waiting, approved and rejected, counted from the table itself (two queries, nothing stored)."""
        decided = {name: 0 for name in DECIDED}
        for row in (self.model.objects.filter(**{f'{self.status_field}__in': DECIDED}).order_by()
                    .values(self.status_field).annotate(n=Count('pk'))):
            decided[row[self.status_field]] = row['n']
        return {'pending': self.pending().count(), **decided}

    def filtered(self, filters: Filters):
        queryset = self.for_status(filters.status)
        if filters.date_from:
            queryset = queryset.filter(**{f'{self.date_field}__date__gte': filters.date_from})
        if filters.date_to:
            queryset = queryset.filter(**{f'{self.date_field}__date__lte': filters.date_to})
        if filters.q:
            match = Q()
            for lookup in self.search:
                match |= Q(**{f'{lookup}__icontains': filters.q})
            if filters.q.isdigit():
                match |= Q(pk=int(filters.q))                    # a number is also tried as the record's own ID
            queryset = queryset.filter(match)
        return queryset


def _name(artist: ArtistProfile) -> str:
    return artist.display_name or artist.user.name


def _label(name) -> str:
    return name.title() if name else 'Unknown'


def _artist_row(profile: ArtistProfile) -> ApprovalRow:
    return ApprovalRow('artist', 'Artist onboarding', profile.artist_id, _name(profile),
                       f'Onboarding review{" · " + profile.city if profile.city else ""}', profile.submitted_on,
                       _label(profile.approval_status.name if profile.approval_status else None),
                       reverse('admin:artists_artistprofile_change', args=[profile.pk]))


def _document_row(document: ArtistDocument) -> ApprovalRow:
    kind = document.get_document_type_display()
    title = f'{kind} · {document.get_id_type_display()}' if document.id_type else kind
    return ApprovalRow('document', 'Document', document.document_id, _name(document.artist), title, document.created_at,
                       _label(document.verification_status.name if document.verification_status else None),
                       reverse('admin:artists_artistdocument_change', args=[document.pk]))


def _portfolio_row(item: Portfolio) -> ApprovalRow:
    parts = [item.get_media_type_display(), item.sub_category.name] + ([item.caption] if item.caption else [])
    return ApprovalRow('portfolio', 'Portfolio', item.portfolio_id, _name(item.artist), ' · '.join(parts), item.created_at,
                       _label(item.approval_status.name if item.approval_status else None),
                       reverse('admin:artists_portfolio_change', args=[item.pk]))


def _brand_row(request: BrandRequest) -> ApprovalRow:
    return ApprovalRow('brand', 'Brand request', request.request_id, _name(request.artist), request.name, request.created_at, _label(request.status),
                       reverse('admin:artists_brandrequest_change', args=[request.pk]))


SOURCES = (
    # Waiting = sent for review and still pending: the same rule as the review queue (ArtistProfile.get_review_queue). A rejection clears the
    # "sent for review" time, so for a decided artist the date shown is when the profile was created.
    Source('artist', 'Artist onboarding', ArtistProfile, 'artists.view_artistprofile', 'submitted_on', 'approval_status__name',
           lambda: ArtistProfile.objects.select_related('user', 'approval_status')
           .annotate(submitted_on=Coalesce('submitted_for_review_at', 'created_at')),
           lambda queryset: queryset.filter(submitted_for_review_at__isnull=False),
           ('display_name', 'user__name', 'user__phone_number', 'city'), _artist_row),
    Source('document', 'Document', ArtistDocument, 'artists.view_artistdocument', 'created_at', 'verification_status__name',
           lambda: ArtistDocument.objects.select_related('artist__user', 'verification_status'),
           lambda queryset: queryset, ARTIST_SEARCH + ('document_type', 'id_type'), _document_row),
    # An item an artist has hidden (inactive) is not waiting for anyone.
    Source('portfolio', 'Portfolio', Portfolio, 'artists.view_portfolio', 'created_at', 'approval_status__name',
           lambda: Portfolio.objects.select_related('artist__user', 'sub_category', 'approval_status'),
           lambda queryset: queryset.filter(is_active=True), ARTIST_SEARCH + ('caption', 'sub_category__name'), _portfolio_row),
    Source('brand', 'Brand request', BrandRequest, 'artists.view_brandrequest', 'created_at', 'status',
           lambda: BrandRequest.objects.select_related('artist__user'), lambda queryset: queryset, ARTIST_SEARCH + ('name',), _brand_row),
)


def visible_sources(user) -> list:
    return [source for source in SOURCES if user.has_perm(source.permission)]


def listing(user, filters: Filters, page: int = 1, per_page: int = PER_PAGE) -> dict:
    """One page of the merged list, newest first, and the total. Each source is asked for no more than the rows the requested page can reach,
    so no table is read whole."""
    sources = [source for source in visible_sources(user) if not filters.type_key or source.key == filters.type_key]
    page = max(page, 1)
    reach = page * per_page
    total, rows = 0, []
    for source in sources:
        queryset = source.filtered(filters)
        total += queryset.count()
        rows.extend(source.row(obj) for obj in queryset.order_by(f'-{source.date_field}', '-pk')[:reach])
    rows.sort(key=lambda row: (row.submitted_at, row.record_id), reverse=True)
    pages = max((total + per_page - 1) // per_page, 1)
    page = min(page, pages)
    start = (page - 1) * per_page
    return {'rows': rows[start:start + per_page], 'total': total, 'page': page, 'pages': pages,
            'has_previous': page > 1, 'has_next': page < pages}


def summary(user) -> dict:
    """The overview shown above the list: for every type the staff member may view, its pending, approved and rejected counts, and the totals.
    Always over all records, whatever the list is filtered to, and always read from the tables as they are now."""
    types = [{'key': source.key, 'label': source.label, **source.counts()} for source in visible_sources(user)]
    return {'types': types, **{name: sum(item[name] for item in types) for name in ('pending', *DECIDED)}}
