import logging
import os
import tempfile
from datetime import timedelta

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.core.files import File
from django.db.models import F
from django.utils import timezone

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models.portfolio import Portfolio
from sunndari_apps.common import video as video_tools
from sunndari_apps.common.queueing import enqueue
from sunndari_apps.common.uploads import optimize_image
from sunndari_apps.notifications.utils import NotificationService

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
SOFT_LIMIT = Configurations.video_transcode_timeout_seconds + 120


def _fail(item: Portfolio, message: str) -> None:
    """The item stays in the artist's list as 'failed' with a plain reason, and the original is kept so nothing is lost."""
    Portfolio.objects.filter(pk=item.pk).update(processing_status='failed', processing_error=message[:300])
    _tell_artist(item, 'Video could not be processed', message)


def _tell_artist(item: Portfolio, title: str, message: str) -> None:
    from sunndari_apps.artists.models.artist_profile import ArtistProfile
    user_id = ArtistProfile.objects.filter(artist_id=item.artist_id).values_list('user_id', flat=True).first()
    if user_id:
        NotificationService.notify(user_id=user_id, title=title, message=message, type='generic')


@shared_task(bind=True, soft_time_limit=SOFT_LIMIT, time_limit=SOFT_LIMIT + 60)
def process_portfolio_video(self, portfolio_id: int) -> str:
    """Shrinks one uploaded portfolio video (H.264 + AAC MP4, 1080 pixels on the short side) and takes its poster picture.
    Safe to run twice or after a crash: the item is claimed first with an atomic update, so a second run does nothing, and
    a failure leaves the original in place. The compressed file replaces the item's file only once it has been checked."""
    claimed = Portfolio.objects.filter(pk=portfolio_id, processing_status='pending').update(
        processing_status='processing', processing_started_at=timezone.now(), processing_attempts=F('processing_attempts') + 1,
    )
    if not claimed:
        return 'not pending'
    item = Portfolio.objects.get(pk=portfolio_id)
    if not item.original_file:
        _fail(item, Constants.video_processing_failed)
        return 'no original'
    try:
        with tempfile.TemporaryDirectory(prefix='portfolio_video_') as workdir:
            extension = os.path.splitext(item.original_file.name)[1].lower()
            result = video_tools.transcode(item.original_file.path, extension, workdir)
            with open(result['video_path'], 'rb') as handle:
                item.file.save('video.mp4', File(handle), save=False)
            if result['poster_path']:
                with open(result['poster_path'], 'rb') as handle:
                    item.poster.save('poster.webp', optimize_image(File(handle)), save=False)
            if not Portfolio.objects.filter(pk=item.pk).exists():
                item.file.delete(save=False)         # the artist deleted it meanwhile: it must not come back
                if item.poster:
                    item.poster.delete(save=False)
                return 'deleted'
            original = item.original_file
            item.duration_seconds = int(round(result['duration']))
            item.processing_status = 'ready'
            item.processing_error = None
            item.original_file = None
            # Only what this job produced: `item` was read before the (long) processing, so saving all of it would undo an
            # admin's review or the artist's own edits made in the meantime.
            item.save(update_fields=['file', 'poster', 'duration_seconds', 'processing_status', 'processing_error',
                                     'original_file', 'updated_at'])
            original.delete(save=False)              # only after the compressed copy is safely saved
    except video_tools.VideoRejected as error:
        _fail(item, str(error))
        return 'rejected'
    except SoftTimeLimitExceeded:
        _fail(item, Constants.video_processing_failed)
        logger.warning('Portfolio video %s took too long to process', portfolio_id)
        return 'timeout'
    except Exception:
        logger.exception('Portfolio video %s could not be processed', portfolio_id)
        _fail(item, Constants.video_processing_failed)
        return 'failed'
    _tell_artist(item, 'Your video is ready', 'Your portfolio video has been processed and is now in your portfolio.')
    return 'ready'


@shared_task
def requeue_stuck_portfolio_videos() -> dict:
    """Runs every few minutes (see CELERY_BEAT_SCHEDULE). A video still 'pending' after a while was never picked up (the broker
    was down when it was uploaded); one 'processing' for far longer than the time limit lost its worker. Each is queued
    again, up to MAX_ATTEMPTS times, then marked failed so the artist is not left waiting."""
    now = timezone.now()
    requeued = failed = 0
    stale_pending = Portfolio.objects.filter(processing_status='pending', created_at__lt=now - timedelta(minutes=10))
    stale_processing = Portfolio.objects.filter(
        processing_status='processing', processing_started_at__lt=now - timedelta(seconds=SOFT_LIMIT + 300),
    )
    for item in list(stale_processing):
        Portfolio.objects.filter(pk=item.pk, processing_status='processing').update(processing_status='pending')
    for item in list(stale_pending) + list(stale_processing):
        item.refresh_from_db()
        if item.processing_status != 'pending':
            continue
        if item.processing_attempts >= MAX_ATTEMPTS:
            _fail(item, Constants.video_processing_failed)
            failed += 1
        elif enqueue(process_portfolio_video, item.pk):
            requeued += 1
    return {'requeued': requeued, 'failed': failed}


@shared_task(bind=True, max_retries=3, default_retry_delay=120)
def send_admin_onboarding_alert(self, artist_id: int) -> str:
    """SMS to the admin that this artist finished onboarding (see artists/admin_alert.py). Safe to run twice: the send is claimed
    first, so a duplicate does nothing, and the claim is handed back if the gateway refuses so the retry (3 more tries, 2 minutes
    apart) can finish the job. If it still fails it is logged and dropped; the artist is already waiting in the review queue."""
    from sunndari_apps.artists.admin_alert import AdminOnboardingAlert
    from sunndari_apps.authentication.utils import SMSDeliveryError
    try:
        return AdminOnboardingAlert.deliver(artist_id)
    except SMSDeliveryError as error:
        if self.request.retries >= self.max_retries:
            logger.error('Admin onboarding alert for artist %s was not delivered', artist_id)
            return 'failed'
        raise self.retry(exc=error)
