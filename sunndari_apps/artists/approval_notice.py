from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.notifications.utils import NotificationService


def notify_artist_approved(artist_id: int) -> None:
    """The one place the 'you are approved' push is built, so the admin panel API and Django admin send the same thing: the artist's
    own device gets type=artist_approved, artist_id and role=artist (the role comes from their account). The words depend on whether
    they can already take bookings. Best-effort like every notification: it never fails the approval that triggered it."""
    artist = ArtistProfile.get(artist_id=artist_id)
    if not artist:
        return
    NotificationService.notify(
        user_id=artist['user_id'], title='Profile approved',
        message=(
            'Your artist profile has been approved. You can now receive bookings.'
            if ArtistProfile.is_eligible(artist_id) else
            'Your artist profile has been approved. Complete your registration payment to start receiving bookings.'
        ),
        type='artist_approved', reference_id=artist_id, extra={'artist_id': artist_id},
    )
