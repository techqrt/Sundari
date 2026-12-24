"""The bell in the Django admin: the artists who finished onboarding and wait for approval. It reads the same Notification rows
the admin app gets (one per admin per artist), shown here once per artist, and is polled by static/notifications/admin_bell.js.
Only a logged-in admin-site user (active staff) may read or change it."""
from django.contrib import admin
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from sunndari_apps.artists.admin_notification import TYPE
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.notifications.models.notification import Notification

LIMIT = 20
SCAN = 400          # recent rows looked at: with a few admins that is far more than LIMIT artists


def _allowed(request) -> bool:
    return admin.site.has_permission(request)


def _items() -> list:
    rows = list(Notification.objects.filter(type=TYPE).order_by('-created_at', '-notification_id')
                .values('reference_id', 'message', 'created_at', 'is_read')[:SCAN])
    latest = {}
    for row in rows:                                         # newest first: the first row of an artist is its latest round
        entry = latest.setdefault(row['reference_id'], {**row, 'is_read': True})
        if not row['is_read']:
            entry['is_read'] = False                         # unread in any admin's copy = still new for the bell
    items = list(latest.values())[:LIMIT]
    names = {p.artist_id: (p.display_name or p.user.name) for p in
             ArtistProfile.objects.filter(artist_id__in=[i['reference_id'] for i in items]).select_related('user')}
    return [{
        'artistId': item['reference_id'],
        'artistName': names.get(item['reference_id']) or 'Artist',
        'message': item['message'],
        'createdAt': item['created_at'].isoformat(),
        'isRead': item['is_read'],
        'url': reverse('admin:artists_artistprofile_change', args=[item['reference_id']]),
    } for item in items]


@require_GET
@ensure_csrf_cookie
def bell_list(request):
    if not _allowed(request):
        return JsonResponse({'detail': 'forbidden'}, status=403)
    items = _items()
    return JsonResponse({'unread': sum(1 for i in items if not i['isRead']), 'items': items})


@require_POST
def bell_read(request):
    """Marks one artist's notifications read (artist_id), or all of them (no artist_id), for every admin's copy."""
    if not _allowed(request):
        return JsonResponse({'detail': 'forbidden'}, status=403)
    rows = Notification.objects.filter(type=TYPE, is_read=False)
    artist_id = request.POST.get('artist_id')
    if artist_id:
        if not artist_id.isdigit():
            return JsonResponse({'detail': 'bad artist_id'}, status=400)
        rows = rows.filter(reference_id=int(artist_id))
    rows.update(is_read=True, updated_at=timezone.now())
    return JsonResponse({'ok': True})
