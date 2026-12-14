import logging
import unicodedata

from django.core.cache import cache
from django.db import transaction

from sunndari.config import Configurations
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.utils import send_admin_sms

logger = logging.getLogger(__name__)

CLAIM_SECONDS = 7 * 24 * 3600
DEFAULT_TEMPLATE = ('Sunndari: Naye artist ne onboarding poori kar li hai. Artist: {name}, ID: {artist_id}. '
                    'Kripya admin panel mein review karke approve karein. - Sunndari')


class AdminOnboardingAlert:
    """Tells the admin, by SMS, that an artist has finished onboarding and is waiting for review. It is queued once when the artist
    submits (see ArtistOnboardingView.submit_extract), after the submission is saved, and a problem here never touches the
    submission: the artist is already in the review queue whatever happens to the SMS."""

    @staticmethod
    def queue(artist_id: int) -> None:
        if not Configurations.admin_alert_phone:
            return
        from sunndari_apps.artists.tasks import send_admin_onboarding_alert
        from sunndari_apps.common.queueing import enqueue
        transaction.on_commit(lambda: enqueue(send_admin_onboarding_alert, artist_id))

    @staticmethod
    def _display_name(profile: ArtistProfile) -> str:
        name = profile.display_name or profile.user.name or 'Artist'
        # The gateway sends plain GSM text (DCS 0), where Hindi or Gujarati letters could arrive garbled or be refused, and the artist's ID
        # already says who it is. So: accents reduced to their plain letters (Zoë -> Zoe), then Latin letters, digits, spaces and . ' - only.
        name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode()
        name = ''.join(ch for ch in name if ch.isalnum() or ch in " .'-")
        return ' '.join(name.split())[:30] or 'Artist'

    @staticmethod
    def deliver(artist_id: int) -> str:
        """Sends the SMS for the artist's current submission, at most once. Returns what happened. Raises SMSDeliveryError when the
        gateway did not accept it, after handing the claim back so the retry can send it."""
        phone = Configurations.admin_alert_phone
        if not phone:
            return 'disabled'
        profile = ArtistProfile.objects.select_related('user', 'approval_status').filter(artist_id=artist_id).first()
        if profile is None or profile.submitted_for_review_at is None or not profile.approval_status or profile.approval_status.name != 'pending':
            return 'not waiting for review'                          # rejected, approved or withdrawn since it was queued
        claim = f'admin-onboarding-alert:{profile.artist_id}:{profile.submitted_for_review_at.isoformat()}'
        if not cache.add(claim, 1, CLAIM_SECONDS):
            return 'already sent'
        values = {'name': AdminOnboardingAlert._display_name(profile), 'artist_id': profile.artist_id}
        try:
            text = Configurations.sms_admin_onboarding_template.format(**values)
        except (KeyError, IndexError, ValueError):
            # A typo in the server setting (an unknown or unbalanced {placeholder}) must not lose the alert: use the approved wording.
            text = DEFAULT_TEMPLATE.format(**values)
        if not text.strip():
            text = DEFAULT_TEMPLATE.format(**values)
        try:
            send_admin_sms(phone, text)
        except Exception:
            cache.delete(claim)
            raise
        return 'sent'
