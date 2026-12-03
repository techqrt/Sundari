"""R3: portfolio videos are shrunk by the server in the background (H.264 + AAC MP4, 1080 pixels on the short side).

THREE LAYERS, and what each can prove:
  * rules and commands: pure, run everywhere (what is allowed, what ffmpeg is told to do, including the safety flags);
  * orchestration: the upload, the task, retries and visibility, run everywhere with ffmpeg replaced by a stand-in;
  * real encoding: needs ffmpeg and ffprobe installed, and is SKIPPED without them. Only this layer can show that the
    compressed file is really H.264 and really smaller; run `python manage.py test tests.test_video_pipeline` on a machine with
    ffmpeg to execute it."""
import io
import json
import os
import shutil
import subprocess
import tempfile
from datetime import timedelta
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, Portfolio
from sunndari_apps.artists.tasks import MAX_ATTEMPTS, process_portfolio_video, requeue_stuck_portfolio_videos
from sunndari_apps.common import video as video_tools
from tests.portfolio_approval import approve_portfolio
from sunndari_apps.common.video import VideoRejected, parse_probe, probe_command, transcode_command
from sunndari_apps.notifications.models.notification import Notification
from tests.test_artists import make_authenticated_client, make_image_bytes, make_sub_category
from tests.test_customers import make_customer, make_location_type, make_location_preference, make_package

PORTFOLIO_URL = '/artists/portfolio/create/'
HAVE_FFMPEG = video_tools.ffmpeg_available()


def probe_document(format_name='mov,mp4,m4a,3gp,3g2,mj2', duration='12.5', width=1920, height=1080, audio=True, codec='h264', attached_pic=False):
    streams = [{'codec_type': 'video', 'codec_name': codec, 'width': width, 'height': height, 'disposition': {'attached_pic': 1 if attached_pic else 0}}]
    if audio:
        streams.append({'codec_type': 'audio', 'codec_name': 'aac'})
    return {'format': {'format_name': format_name, 'duration': duration}, 'streams': streams}


MP4_BYTES = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 200


# ───────────────────────────── layer 1: rules and commands (no ffmpeg needed) ─────────────────────────────

class ProbeRulesTest(TestCase):

    def test_a_normal_phone_video_is_accepted(self):
        facts = parse_probe(probe_document(), '.mp4')
        self.assertEqual((facts['width'], facts['height'], facts['has_audio'], facts['video_codec']), (1920, 1080, True, 'h264'))
        self.assertAlmostEqual(facts['duration'], 12.5)

    def test_every_allowed_container_is_accepted_for_its_extensions(self):
        for extension in ('.mp4', '.mov', '.m4v', '.3gp'):
            parse_probe(probe_document(), extension)
        parse_probe(probe_document(format_name='matroska,webm', codec='vp9'), '.webm')

    def test_the_container_must_match_the_extension(self):
        for name, extension in (('matroska,webm', '.mp4'), ('mov,mp4,m4a,3gp,3g2,mj2', '.webm'), ('mpegts', '.mp4'), ('hls', '.mp4'),
                                ('concat', '.mov'), ('image2', '.mp4'), ('', '.mp4'), ('avi', '.mp4'), ('rtsp', '.mp4')):
            with self.assertRaises(VideoRejected, msg=name):
                parse_probe(probe_document(format_name=name), extension)

    def test_a_file_without_a_real_video_stream_is_refused(self):
        document = probe_document(audio=True)
        document['streams'] = [s for s in document['streams'] if s['codec_type'] != 'video']
        with self.assertRaises(VideoRejected):
            parse_probe(document, '.mp4')                                    # audio only
        with self.assertRaises(VideoRejected):
            parse_probe(probe_document(attached_pic=True), '.mp4')            # a cover picture is not a video
        with self.assertRaises(VideoRejected):
            parse_probe({'format': {'format_name': 'mov,mp4,m4a,3gp,3g2,mj2', 'duration': '5'}, 'streams': []}, '.mp4')
        with self.assertRaises(VideoRejected):
            parse_probe({}, '.mp4')

    def test_absurd_or_missing_dimensions_are_refused(self):
        for width, height in ((0, 0), (1920, 0), (0, 1080), (9000, 1080), (1080, 9000), (100000, 100000)):
            with self.assertRaises(VideoRejected, msg=(width, height)):
                parse_probe(probe_document(width=width, height=height), '.mp4')
        parse_probe(probe_document(width=8192, height=4320), '.mp4')          # the largest allowed side

    def test_the_length_limit_has_a_one_second_slack(self):
        limit = Configurations.video_max_seconds
        parse_probe(probe_document(duration=str(limit)), '.mp4')
        parse_probe(probe_document(duration=str(limit + 1)), '.mp4')
        with self.assertRaises(VideoRejected) as caught:
            parse_probe(probe_document(duration=str(limit + 1.5)), '.mp4')
        self.assertIn(f'{limit} seconds maximum', str(caught.exception))

    def test_a_missing_or_nonsense_duration_is_refused(self):
        for duration in (None, '0', '-3', 'N/A', 'abc', ''):
            document = probe_document(duration=duration)
            if duration is None:
                document['format'].pop('duration')
            with self.assertRaises(VideoRejected, msg=duration):
                parse_probe(document, '.mp4')

    def test_the_duration_can_come_from_the_stream_when_the_container_has_none(self):
        document = probe_document()
        document['format'].pop('duration')
        document['streams'][0]['duration'] = '8.0'
        self.assertAlmostEqual(parse_probe(document, '.mp4')['duration'], 8.0)

    def test_the_length_limit_follows_the_setting(self):
        with patch.object(Configurations, 'video_max_seconds', 30):
            with self.assertRaises(VideoRejected):
                parse_probe(probe_document(duration='45'), '.mp4')


class CommandSafetyTest(TestCase):
    """What ffmpeg is told to do with an untrusted file."""

    def position(self, command, flag):
        return command.index(flag)

    def test_the_probe_reads_one_named_format_from_a_local_file_only(self):
        command = probe_command('/tmp/in.mp4', '.mp4')
        self.assertEqual(command[0], 'ffprobe')
        self.assertEqual(command[command.index('-protocol_whitelist') + 1], 'file')
        self.assertEqual(command[command.index('-f') + 1], 'mov,mp4,m4a,3gp,3g2,mj2')
        self.assertLess(command.index('-protocol_whitelist'), command.index('-i'))
        self.assertLess(command.index('-f'), command.index('-i'))
        self.assertEqual(probe_command('/tmp/in.webm', '.webm')[probe_command('/tmp/in.webm', '.webm').index('-f') + 1], 'matroska,webm')

    def test_the_transcode_is_confined_and_strips_metadata(self):
        command = transcode_command('/tmp/in.mov', '.mov', '/tmp/out.mp4', True)
        self.assertIn('-nostdin', command)
        self.assertEqual(command[command.index('-protocol_whitelist') + 1], 'file')
        self.assertLess(command.index('-protocol_whitelist'), command.index('-i'))
        self.assertEqual(command[command.index('-f') + 1], 'mov,mp4,m4a,3gp,3g2,mj2')
        self.assertEqual(command[command.index('-map_metadata') + 1], '-1')
        self.assertEqual(command[command.index('-map_chapters') + 1], '-1')
        for flag in ('-sn', '-dn'):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index('-movflags') + 1], '+faststart')
        self.assertEqual(command[-3:], ['-f', 'mp4', '/tmp/out.mp4'])
        self.assertEqual(command[command.index('-i') + 1], '/tmp/in.mov')
        self.assertNotIn('http', ' '.join(command).lower())

    def test_it_makes_h264_with_aac_and_the_configured_quality(self):
        command = transcode_command('/tmp/in.mp4', '.mp4', '/tmp/out.mp4', True)
        self.assertEqual(command[command.index('-c:v') + 1], 'libx264')
        self.assertEqual(command[command.index('-c:a') + 1], 'aac')
        self.assertEqual(command[command.index('-crf') + 1], str(Configurations.video_crf))
        self.assertEqual(command[command.index('-preset') + 1], Configurations.video_preset)
        self.assertEqual(command[command.index('-b:a') + 1], f'{Configurations.video_audio_kbps}k')
        with patch.object(Configurations, 'video_crf', 30), patch.object(Configurations, 'video_threads', 1):
            tuned = transcode_command('/tmp/in.mp4', '.mp4', '/tmp/out.mp4', True)
        self.assertEqual(tuned[tuned.index('-crf') + 1], '30')
        self.assertEqual(tuned[tuned.index('-threads') + 1], '1')

    def test_audio_is_mapped_only_when_the_video_has_it(self):
        with_audio = transcode_command('/tmp/in.mp4', '.mp4', '/tmp/out.mp4', True)
        silent = transcode_command('/tmp/in.mp4', '.mp4', '/tmp/out.mp4', False)
        self.assertIn('0:a:0', with_audio)
        self.assertNotIn('0:a:0', silent)
        self.assertNotIn('-c:a', silent)
        self.assertEqual(silent[silent.index('-map') + 1], '0:v:0')               # only the first video stream

    def test_the_short_side_is_capped_but_never_enlarged_and_the_length_is_capped(self):
        command = transcode_command('/tmp/in.mp4', '.mp4', '/tmp/out.mp4', True)
        scale = command[command.index('-vf') + 1]
        self.assertIn(f'min({Configurations.video_short_side_px},iw)', scale)
        self.assertIn(f'min({Configurations.video_short_side_px},ih)', scale)
        self.assertIn('-2', scale)                                              # the other side keeps the proportions, even
        self.assertIn('format=yuv420p', scale)                                  # plays on every phone
        self.assertEqual(command[command.index('-t') + 1], str(Configurations.video_max_seconds + 1))

    def test_a_process_runs_at_low_priority_with_a_time_limit_and_no_inherited_secrets(self):
        captured = {}

        def fake_run(command, **kwargs):
            captured.update(command=command, **kwargs)
            return subprocess.CompletedProcess(command, 0, '{}', '')

        with patch('sunndari_apps.common.video.subprocess.run', fake_run), patch('sunndari_apps.common.video.shutil.which', return_value='/usr/bin/nice'):
            video_tools._run(['ffprobe', '-i', 'x'], 7)
        self.assertEqual(captured['command'][:3], ['nice', '-n', '10'])
        self.assertEqual(captured['timeout'], 7)
        self.assertEqual(set(captured['env']), {'PATH', 'LC_ALL'})              # nothing like DB passwords is passed along

    def test_a_timeout_becomes_a_processing_error(self):
        with patch('sunndari_apps.common.video.subprocess.run', side_effect=subprocess.TimeoutExpired('ffmpeg', 1)):
            with self.assertRaises(video_tools.VideoProcessingError):
                video_tools._run(['ffmpeg'], 1)

    def test_inspect_refuses_when_ffprobe_cannot_read_the_file_or_prints_nonsense(self):
        for result in (subprocess.CompletedProcess([], 1, '', 'Invalid data'), subprocess.CompletedProcess([], 0, 'not json', ''),
                       subprocess.CompletedProcess([], 0, '{}', '')):
            with patch('sunndari_apps.common.video._run', return_value=result):
                with self.assertRaises(VideoRejected):
                    video_tools.inspect('/tmp/x.mp4', '.mp4')


# ───────────────────────────── layer 2: orchestration (ffmpeg replaced) ─────────────────────────────

class VideoBase(TestCase):

    def setUp(self):
        self.client_, self.user = make_authenticated_client(phone_number='+919800160001')
        self.profile = ArtistProfile.objects.get(user_id=self.user.user_id)
        self.sub = make_sub_category()

    def upload(self, data=MP4_BYTES, name='clip.mp4', client=None, **extra):
        return (client or self.client_).post(PORTFOLIO_URL, {
            'media_type': 'video', 'sub_category_id': self.sub.sub_category_id,
            'file': SimpleUploadedFile(name, data, content_type='video/mp4'), **extra,
        }, format='multipart')

    def upload_for_processing(self, **kwargs):
        """An upload while ffmpeg 'exists', with the quick look and the queue replaced."""
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True), \
                patch('sunndari_apps.common.video.inspect', return_value={'duration': 10}), \
                patch('sunndari_apps.artists.views.portfolio.enqueue', return_value=True) as queue:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.upload(**kwargs)
        return response, queue

    @staticmethod
    def fake_result(workdir, poster=True, duration=9.6):
        video = os.path.join(workdir, 'video.mp4')
        with open(video, 'wb') as handle:
            handle.write(b'\x00\x00\x00\x18ftypisom' + b'COMPRESSED' * 20)
        poster_path = None
        if poster:
            poster_path = os.path.join(workdir, 'poster.jpg')
            with open(poster_path, 'wb') as handle:
                handle.write(make_image_bytes('JPEG'))
        return {'video_path': video, 'poster_path': poster_path, 'duration': duration, 'width': 1080, 'height': 1920, 'size_bytes': 220}

    def pending_item(self):
        response, _ = self.upload_for_processing()
        self.assertEqual(response.status_code, 201, response.content)
        return Portfolio.objects.get(portfolio_id=response.json()['data']['portfolio_id'])

    def run_task(self, item, transcode=None):
        def default(source, extension, workdir):
            return self.fake_result(workdir)
        with patch('sunndari_apps.artists.tasks.video_tools.transcode', side_effect=transcode or default):
            return process_portfolio_video.run(item.portfolio_id)


class UploadFlowTest(VideoBase):

    def test_without_ffmpeg_a_video_is_stored_as_sent_under_the_old_limit(self):
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=False):
            response = self.upload()
            self.assertEqual(response.status_code, 201, response.content)
            self.assertEqual(response.json()['data']['processing_status'], 'ready')
            item = Portfolio.objects.get()
            self.assertEqual((item.processing_status, bool(item.file), bool(item.original_file)), ('ready', True, False))
            too_big = SimpleUploadedFile('big.mp4', MP4_BYTES + b'0' * (50 * 1024 * 1024), content_type='video/mp4')
            refused = self.client_.post(PORTFOLIO_URL, {'media_type': 'video', 'sub_category_id': self.sub.sub_category_id, 'file': too_big}, format='multipart')
            self.assertEqual(refused.status_code, 400)

    def test_with_ffmpeg_the_upload_is_queued_stored_privately_and_answers_at_once(self):
        response, queue = self.upload_for_processing()
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()['data']
        self.assertEqual(data['processing_status'], 'pending')
        self.assertIn('being processed', response.json()['message'])
        item = Portfolio.objects.get(portfolio_id=data['portfolio_id'])
        self.assertEqual((item.processing_status, item.file.name, item.media_type), ('pending', '', 'video'))
        self.assertTrue(item.original_file)
        self.assertTrue(os.path.abspath(item.original_file.path).startswith(os.path.abspath(settings.PRIVATE_MEDIA_ROOT)))
        with self.assertRaises(ValueError):
            item.original_file.url                                           # the raw upload is never public
        queue.assert_called_once()
        self.assertEqual(queue.call_args.args[1], item.portfolio_id)

    def test_nothing_is_queued_when_the_request_is_refused(self):
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True), \
                patch('sunndari_apps.common.video.inspect', side_effect=VideoRejected(Constants.video_unreadable)), \
                patch('sunndari_apps.artists.views.portfolio.enqueue') as queue:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.upload()
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.video_unreadable, response.json()['message'])
        self.assertFalse(Portfolio.objects.exists())
        queue.assert_not_called()

    def test_the_quick_checks_refuse_what_cannot_be_processed(self):
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True), \
                patch('sunndari_apps.common.video.inspect', return_value={'duration': 5}):
            for name in ('clip.avi', 'clip.mkv', 'clip', 'clip.mp4.exe', 'clip.flv', 'clip.wmv'):
                self.assertEqual(self.upload(name=name).status_code, 400, name)
            empty = self.upload(data=b'')
            self.assertEqual(empty.status_code, 400)
            with patch.object(Configurations, 'video_max_mb', 1):
                big = self.upload(data=MP4_BYTES + b'0' * (1024 * 1024))
            self.assertEqual(big.status_code, 400)
            self.assertIn('1 MB maximum', big.json()['message'])
        self.assertFalse(Portfolio.objects.exists())

    def test_a_clip_over_the_old_fifty_megabytes_is_now_accepted_when_processing_is_possible(self):
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True), \
                patch('sunndari_apps.common.video.inspect', return_value={'duration': 60}), \
                patch('sunndari_apps.artists.views.portfolio.enqueue', return_value=True):
            response = self.upload(data=MP4_BYTES + b'0' * (60 * 1024 * 1024))
        self.assertEqual(response.status_code, 201, response.content)

    def test_the_portfolio_limits_still_apply_to_videos(self):
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True), \
                patch('sunndari_apps.common.video.inspect', return_value={'duration': 5}), \
                patch('sunndari_apps.artists.views.portfolio.enqueue', return_value=True):
            for _ in range(20):
                self.assertEqual(self.upload().status_code, 201)
            over = self.upload()
        self.assertEqual(over.status_code, 400)
        self.assertEqual(Portfolio.objects.count(), 20)

    def test_images_are_unaffected(self):
        response = self.client_.post(PORTFOLIO_URL, {
            'media_type': 'image', 'sub_category_id': self.sub.sub_category_id,
            'file': SimpleUploadedFile('a.jpg', make_image_bytes('JPEG'), content_type='image/jpeg')}, format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        item = Portfolio.objects.get()
        self.assertEqual((item.processing_status, bool(item.file)), ('ready', True))
        self.assertEqual(response.json()['data']['processing_status'], 'ready')

    def test_other_roles_cannot_upload(self):
        customer, _ = make_customer(phone_number='+919800160099')
        with patch('sunndari_apps.artists.views.portfolio.video_tools.ffmpeg_available', return_value=True):
            self.assertEqual(self.upload(client=customer).status_code, 400)
            self.assertEqual(self.upload(client=APIClient()).status_code, 401)


class TaskTest(VideoBase):

    def test_a_good_video_becomes_ready_with_its_poster_and_the_original_is_deleted(self):
        item = self.pending_item()
        original_path = item.original_file.path
        self.assertTrue(os.path.exists(original_path))
        self.assertEqual(self.run_task(item), 'ready')
        item.refresh_from_db()
        self.assertEqual((item.processing_status, item.processing_error, item.duration_seconds), ('ready', None, 10))
        self.assertTrue(item.file.name.endswith('.mp4'))
        self.assertTrue(item.file.name.startswith(f'portfolios/artist_{self.profile.artist_id}/'))
        self.assertIn(b'COMPRESSED', item.file.read())
        self.assertTrue(item.poster.name.endswith('.webp'))
        self.assertEqual(Image.open(io.BytesIO(item.poster.read())).format, 'WEBP')
        self.assertFalse(item.original_file)
        self.assertFalse(os.path.exists(original_path))                       # the raw upload is gone
        self.assertTrue(Notification.objects.filter(user_id=self.user.user_id, title='Your video is ready').exists())

    def test_a_video_without_a_poster_is_still_ready(self):
        item = self.pending_item()
        self.run_task(item, transcode=lambda s, e, w: self.fake_result(w, poster=False))
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'ready')
        self.assertFalse(item.poster)

    def test_a_rejected_video_fails_with_a_plain_reason_and_keeps_the_original(self):
        item = self.pending_item()
        original_path = item.original_file.path

        def reject(source, extension, workdir):
            raise VideoRejected(Constants.video_too_long.format(seconds=90))
        self.assertEqual(self.run_task(item, transcode=reject), 'rejected')
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'failed')
        self.assertIn('too long', item.processing_error)
        self.assertTrue(os.path.exists(original_path))                        # nothing is lost
        self.assertFalse(item.file)
        self.assertTrue(Notification.objects.filter(user_id=self.user.user_id, title='Video could not be processed').exists())

    def test_an_ffmpeg_crash_shows_the_artist_a_safe_message_not_the_error(self):
        item = self.pending_item()

        def crash(source, extension, workdir):
            raise video_tools.VideoProcessingError('ffmpeg exited 1: /var/www/secret/path libx264 error')
        self.assertEqual(self.run_task(item, transcode=crash), 'failed')
        item.refresh_from_db()
        self.assertEqual((item.processing_status, item.processing_error), ('failed', Constants.video_processing_failed))
        self.assertNotIn('secret', item.processing_error)
        self.assertTrue(os.path.exists(item.original_file.path))

    def test_a_task_timeout_fails_the_item_cleanly(self):
        item = self.pending_item()

        def slow(source, extension, workdir):
            raise SoftTimeLimitExceeded()
        self.assertEqual(self.run_task(item, transcode=slow), 'timeout')
        item.refresh_from_db()
        self.assertEqual((item.processing_status, item.processing_error), ('failed', Constants.video_processing_failed))

    def test_a_failure_while_saving_the_result_keeps_the_original(self):
        item = self.pending_item()
        with patch('sunndari_apps.artists.tasks.optimize_image', side_effect=RuntimeError('disk full')):
            self.assertEqual(self.run_task(item), 'failed')
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'failed')
        self.assertTrue(os.path.exists(item.original_file.path))

    def test_it_only_acts_on_a_pending_item_and_a_second_run_does_nothing(self):
        item = self.pending_item()
        self.assertEqual(self.run_task(item), 'ready')
        calls = []
        self.assertEqual(self.run_task(item, transcode=lambda s, e, w: calls.append(1)), 'not pending')
        self.assertEqual(calls, [])
        self.assertEqual(process_portfolio_video.run(999999), 'not pending')
        other = self.pending_item()
        Portfolio.objects.filter(pk=other.pk).update(processing_status='processing')
        self.assertEqual(self.run_task(other), 'not pending')

    def test_a_missing_original_fails_cleanly(self):
        item = self.pending_item()
        Portfolio.objects.filter(pk=item.pk).update(original_file='')
        self.assertEqual(self.run_task(item), 'no original')
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'failed')

    def test_the_attempt_counter_goes_up_each_time_it_is_claimed(self):
        item = self.pending_item()
        self.run_task(item, transcode=lambda s, e, w: (_ for _ in ()).throw(VideoRejected('x')))
        item.refresh_from_db()
        self.assertEqual(item.processing_attempts, 1)


class StuckVideoTest(VideoBase):

    def age(self, item, minutes):
        Portfolio.objects.filter(pk=item.pk).update(created_at=timezone.now() - timedelta(minutes=minutes))

    def test_a_video_never_picked_up_is_queued_again(self):
        item = self.pending_item()
        self.age(item, 30)
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True) as queue:
            result = requeue_stuck_portfolio_videos.run()
        self.assertEqual(result, {'requeued': 1, 'failed': 0})
        self.assertEqual(queue.call_args.args[1], item.portfolio_id)

    def test_a_recent_pending_video_is_left_alone(self):
        item = self.pending_item()
        self.age(item, 2)
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True) as queue:
            self.assertEqual(requeue_stuck_portfolio_videos.run(), {'requeued': 0, 'failed': 0})
        queue.assert_not_called()

    def test_a_video_whose_worker_died_is_put_back_and_queued(self):
        item = self.pending_item()
        Portfolio.objects.filter(pk=item.pk).update(
            processing_status='processing', processing_started_at=timezone.now() - timedelta(hours=3), processing_attempts=1)
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True):
            self.assertEqual(requeue_stuck_portfolio_videos.run()['requeued'], 1)
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'pending')

    def test_a_video_being_processed_right_now_is_not_disturbed(self):
        item = self.pending_item()
        Portfolio.objects.filter(pk=item.pk).update(processing_status='processing', processing_started_at=timezone.now() - timedelta(minutes=3))
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True) as queue:
            self.assertEqual(requeue_stuck_portfolio_videos.run(), {'requeued': 0, 'failed': 0})
        queue.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'processing')

    def test_after_the_last_attempt_it_is_marked_failed_instead_of_looping_forever(self):
        item = self.pending_item()
        self.age(item, 30)
        Portfolio.objects.filter(pk=item.pk).update(processing_attempts=MAX_ATTEMPTS)
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True) as queue:
            self.assertEqual(requeue_stuck_portfolio_videos.run(), {'requeued': 0, 'failed': 1})
        queue.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(item.processing_status, 'failed')

    def test_finished_items_are_never_touched(self):
        item = self.pending_item()
        self.run_task(item)
        self.age(item, 600)
        with patch('sunndari_apps.artists.tasks.enqueue', return_value=True) as queue:
            self.assertEqual(requeue_stuck_portfolio_videos.run(), {'requeued': 0, 'failed': 0})
        queue.assert_not_called()

    def test_the_job_is_scheduled_and_registered(self):
        names = [entry['task'] for entry in settings.CELERY_BEAT_SCHEDULE.values()]
        self.assertIn('sunndari_apps.artists.tasks.requeue_stuck_portfolio_videos', names)
        from sunndari.celery import app
        app.loader.import_default_modules()
        self.assertIn('sunndari_apps.artists.tasks.process_portfolio_video', app.tasks)


class VisibilityTest(VideoBase):

    def make_states(self):
        pending = self.pending_item()
        ready = self.pending_item()
        self.run_task(ready)
        failed = self.pending_item()
        self.run_task(failed, transcode=lambda s, e, w: (_ for _ in ()).throw(VideoRejected(Constants.video_unreadable)))
        return pending, ready, failed

    def test_the_artist_sees_every_item_with_its_status(self):
        pending, ready, failed = self.make_states()
        response = self.client_.get('/artists/portfolio/get_all/')
        self.assertEqual(response.status_code, 200, response.content)
        rows = {r['portfolioId']: r for r in response.json()['data']['data']}
        self.assertEqual({k: rows[k]['processingStatus'] for k in rows}, {pending.pk: 'pending', ready.pk: 'ready', failed.pk: 'failed'})
        self.assertEqual(rows[ready.pk]['durationSeconds'], 10)
        self.assertTrue(rows[ready.pk]['posterUrl'].endswith('.webp'))
        self.assertTrue(rows[ready.pk]['fileUrl'].endswith('.mp4'))
        self.assertEqual(rows[failed.pk]['processingError'], Constants.video_unreadable)
        self.assertFalse(rows[pending.pk]['fileUrl'])                             # nothing playable yet
        single = self.client_.get('/artists/portfolio/get/', {'portfolio_id': ready.pk}).json()['data']
        self.assertEqual(single['processingStatus'], 'ready')

    def test_customers_see_only_ready_videos(self):
        from tests.test_customers import make_customer
        pending, ready, failed = self.make_states()
        approve_portfolio(artist=self.profile)                             # all three: processing still decides
        make_package(self.profile, sub_category=self.sub, price=1000, duration=60)
        make_location_preference(self.profile, make_location_type('Home Visit'))
        ArtistProfile.objects.filter(pk=self.profile.pk).update(is_accepting_bookings=True, registration_fee_exempt=True)
        from sunndari_apps.core.models.approval_status import ApprovalStatus
        approved, _ = ApprovalStatus.objects.get_or_create(name='approved', defaults={'description': 'Approved'})
        ArtistProfile.objects.filter(pk=self.profile.pk).update(approval_status=approved)
        customer, _ = make_customer(phone_number='+919800160050')
        page = customer.get('/customers/artists/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(page.status_code, 200, page.content)
        ids = [item['portfolioId'] for item in page.json()['data']['portfolio']]
        self.assertEqual(ids, [ready.pk])
        listing = customer.get('/artists/portfolio/get_all/', {'artist_id': self.profile.artist_id})
        self.assertEqual([r['portfolioId'] for r in listing.json()['data']['data']], [ready.pk])
        slug = self.client_.get('/artists/profile/share_link/').json()['data']['slug']
        public = APIClient().get('/public/artists/get/', {'slug': slug})
        self.assertEqual(public.status_code, 200, public.content)
        self.assertEqual(len(public.json()['data']['portfolio']), 1)

    def test_images_and_older_items_are_ready_by_default(self):
        item = Portfolio.objects.create(artist=self.profile, file='portfolios/x.jpg', media_type='image', sub_category=self.sub)
        self.assertEqual(item.processing_status, 'ready')
        self.assertIsNone(item.duration_seconds)

    def test_deleting_an_item_removes_all_its_files(self):
        pending = self.pending_item()
        original = pending.original_file.path
        ready = self.pending_item()
        self.run_task(ready)
        ready.refresh_from_db()
        video, poster = ready.file.path, ready.poster.path
        for item in (pending, ready):
            self.assertEqual(self.client_.delete('/artists/portfolio/delete/', {'portfolio_id': item.pk}).status_code, 200)
        for path in (original, video, poster):
            self.assertFalse(os.path.exists(path), path)


# ───────────────────────────── layer 3: real ffmpeg (skipped here when it is not installed) ─────────────────────────────

def make_clip(path, seconds=3, size='1920x1080', audio=True, extra=()):
    command = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=30:duration={seconds}']
    if audio:
        command += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds}']
    command += ['-c:v', 'libx264', '-b:v', '12M', '-pix_fmt', 'yuv420p']
    if audio:
        command += ['-c:a', 'aac']
    command += list(extra) + [path]
    subprocess.run(command, check=True, capture_output=True)


def ffprobe_json(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-print_format', 'json', '-show_format', '-show_streams', path], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


import unittest  # noqa: E402


@unittest.skipUnless(HAVE_FFMPEG, 'ffmpeg and ffprobe are not installed here: the real-encoding checks did not run')
class RealEncodingTest(TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='video_test_')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def run_transcode(self, source, extension='.mp4'):
        workdir = tempfile.mkdtemp(dir=self.dir)
        return video_tools.transcode(source, extension, workdir)

    def test_a_1080p_clip_becomes_a_smaller_h264_mp4_with_aac_audio(self):
        source = self.path('in.mp4')
        make_clip(source)
        result = self.run_transcode(source)
        probe = ffprobe_json(result['video_path'])
        video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
        audio = next(s for s in probe['streams'] if s['codec_type'] == 'audio')
        self.assertEqual((video['codec_name'], audio['codec_name']), ('h264', 'aac'))
        self.assertIn('mp4', probe['format']['format_name'])
        self.assertEqual(video['pix_fmt'], 'yuv420p')
        self.assertLess(os.path.getsize(result['video_path']), os.path.getsize(source))
        self.assertAlmostEqual(float(probe['format']['duration']), 3.0, delta=0.5)

    def test_a_4k_clip_is_brought_down_to_1080_on_its_short_side_keeping_proportions(self):
        source = self.path('in4k.mp4')
        make_clip(source, size='3840x2160', seconds=2)
        result = self.run_transcode(source)
        self.assertEqual((result['width'], result['height']), (1920, 1080))

    def test_a_vertical_phone_clip_keeps_its_orientation(self):
        source = self.path('vertical.mp4')
        make_clip(source, size='1080x1920', seconds=2)
        result = self.run_transcode(source)
        self.assertEqual((result['width'], result['height']), (1080, 1920))

    def test_a_small_clip_is_not_enlarged(self):
        source = self.path('small.mp4')
        make_clip(source, size='640x360', seconds=2)
        result = self.run_transcode(source)
        self.assertEqual((result['width'], result['height']), (640, 360))

    def test_odd_sizes_come_out_even(self):
        source = self.path('odd.mp4')
        make_clip(source, size='1279x719', seconds=2, extra=['-vf', 'scale=1278:718'])
        result = self.run_transcode(source)
        self.assertEqual((result['width'] % 2, result['height'] % 2), (0, 0))

    def test_a_clip_without_sound_is_fine(self):
        source = self.path('silent.mp4')
        make_clip(source, audio=False, seconds=2)
        probe = ffprobe_json(self.run_transcode(source)['video_path'])
        self.assertEqual([s['codec_type'] for s in probe['streams']], ['video'])

    def test_playback_can_start_before_the_download_finishes(self):
        source = self.path('fast.mp4')
        make_clip(source, seconds=2)
        with open(self.run_transcode(source)['video_path'], 'rb') as handle:
            data = handle.read(200000)
        self.assertLess(data.find(b'moov'), data.find(b'mdat'))                # faststart: the index comes first

    def test_location_and_other_metadata_are_not_carried_over(self):
        source = self.path('tagged.mp4')
        make_clip(source, seconds=2, extra=['-metadata', 'location=+26.8467+080.9462/', '-metadata', 'title=Sunita bride house'])
        raw = open(self.run_transcode(source)['video_path'], 'rb').read()
        self.assertNotIn(b'+26.8467', raw)
        self.assertNotIn(b'Sunita', raw)

    def test_it_makes_a_poster_picture(self):
        source = self.path('poster.mp4')
        make_clip(source, seconds=2)
        result = self.run_transcode(source)
        self.assertIsNotNone(result['poster_path'])
        with Image.open(result['poster_path']) as image:
            self.assertGreater(image.width, 100)

    def test_a_video_over_the_length_limit_is_refused(self):
        source = self.path('long.mp4')
        make_clip(source, seconds=Configurations.video_max_seconds + 10, size='320x240', audio=False)
        with self.assertRaises(VideoRejected):
            self.run_transcode(source)

    def test_files_that_are_not_videos_are_refused(self):
        garbage = self.path('garbage.mp4')
        with open(garbage, 'wb') as handle:
            handle.write(os.urandom(5000))
        text = self.path('text.mp4')
        with open(text, 'w') as handle:
            handle.write('hello, this is not a video')
        cut = self.path('cut.mp4')
        make_clip(self.path('whole.mp4'), seconds=2)
        with open(self.path('whole.mp4'), 'rb') as handle, open(cut, 'wb') as out:
            out.write(handle.read(2000))
        for source in (garbage, text, cut):
            with self.assertRaises((VideoRejected, video_tools.VideoProcessingError), msg=source):
                self.run_transcode(source)

    def test_a_crafted_playlist_cannot_make_the_server_fetch_a_network_address(self):
        playlist = self.path('evil.mp4')
        with open(playlist, 'w') as handle:
            handle.write('#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:5,\nhttp://127.0.0.1:9/should-never-be-fetched.ts\n#EXT-X-ENDLIST\n')
        with self.assertRaises(VideoRejected):
            self.run_transcode(playlist)

    def test_a_still_image_renamed_to_mp4_is_refused(self):
        picture = self.path('picture.mp4')
        with open(picture, 'wb') as handle:
            handle.write(make_image_bytes('JPEG'))
        with self.assertRaises(VideoRejected):
            self.run_transcode(picture)

    def test_a_webm_clip_is_processed_when_this_ffmpeg_can_make_one(self):
        encoders = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True).stdout
        if 'libvpx' not in encoders:
            self.skipTest('this ffmpeg has no VP8/VP9 encoder to make a test clip')
        source = self.path('in.webm')
        subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=2', '-c:v', 'libvpx', source], check=True, capture_output=True)
        result = self.run_transcode(source, '.webm')
        self.assertEqual(ffprobe_json(result['video_path'])['streams'][0]['codec_name'], 'h264')
