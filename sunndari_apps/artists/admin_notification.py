import logging

from django.db import transaction

from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.notifications.utils import NotificationService

logger = logging.getLogger(__name__)

TYPE = 'artist_onboarding_completed'
TITLE = 'New artist awaiting approval'


def notify_admins_onboarding_completed(artist_id: int) -> None:
    """Gives every active admin a notification that this artist finished onboarding and waits for review. It is queued once when the
    artist submits (see ArtistOnboardingView.submit_extract), after the submission is saved, so a failed or partial submission never
    gets here. The rows are what the bell in the Django admin lists, and the push, the Firestore copy and the read/unread APIs of the
    admin app work on them like on any other notification. A problem here never touches the submission."""
    transaction.on_commit(lambda: _notify(artist_id))


def _notify(artist_id: int) -> None:
    try:
        profile = ArtistProfile.objects.select_related('user').filter(artist_id=artist_id).first()
        if profile is None or profile.submitted_for_review_at is None:
            return                                           # withdrawn or rejected since it was queued
        name = (profile.display_name or profile.user.name or 'Artist').strip()
        message = f'New artist onboarding completed. {name} (Artist ID: {profile.artist_id}) is awaiting approval.'
        admin_ids = User.objects.filter(role='admin', is_active=True).values_list('user_id', flat=True)
        for admin_id in admin_ids:
            # One per admin per review round: a repeated or retried call finds the one made since this submission.
            if Notification.exists_for_reference(admin_id, TYPE, profile.artist_id, since=profile.submitted_for_review_at):
                continue
            NotificationService.notify(user_id=admin_id, title=TITLE, message=message, type=TYPE, reference_id=profile.artist_id)
    except Exception:
        logger.exception('Admin notification for the onboarding of artist %s failed', artist_id)
