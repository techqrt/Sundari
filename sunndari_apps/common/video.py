"""Portfolio video processing with ffmpeg: look at a video (ffprobe), shrink it (ffmpeg) and take a poster picture.

Nothing here runs inside a web request except the quick look (inspect). The shrinking is done by a background task
(artists/tasks.py). The input is an untrusted file from a phone, so ffmpeg is told exactly what it may be: one named
container format, local files only (no network URLs through a crafted playlist), no stdin, no metadata carried over
(videos hold GPS positions), a time limit and a lower scheduling priority."""
import json
import os
import shutil
import subprocess

from sunndari.config import Configurations
from sunndari.constants import Constants

# What the file's extension says it is -> the ffmpeg demuxer names it may be read as. ffmpeg is never left to guess the
# format of an upload.
MP4_FAMILY = ('.mp4', '.mov', '.m4v', '.3gp')
WEBM_FAMILY = ('.webm',)
ALLOWED_EXTENSIONS = MP4_FAMILY + WEBM_FAMILY
DEMUXERS = {
    'mp4': 'mov,mp4,m4a,3gp,3g2,mj2',
    'webm': 'matroska,webm',
}
MAX_SIDE_PIXELS = 8192                     # nothing bigger than 8K is a phone video; refuses absurd headers


class VideoRejected(ValueError):
    """The upload is not a usable video; the message is safe to show to the artist."""


class VideoProcessingError(RuntimeError):
    """ffmpeg failed or timed out. Details go to the log, never to the artist."""


def ffmpeg_available() -> bool:
    return bool(shutil.which('ffmpeg')) and bool(shutil.which('ffprobe'))


def _family(extension: str) -> str:
    return 'webm' if extension.lower() in WEBM_FAMILY else 'mp4'


def _run(command: list, timeout: int) -> subprocess.CompletedProcess:
    if shutil.which('nice'):
        command = ['nice', '-n', '10'] + command
    environment = {'PATH': os.environ.get('PATH', ''), 'LC_ALL': 'C'}
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=environment, check=False)
    except subprocess.TimeoutExpired:
        raise VideoProcessingError('ffmpeg timed out')


def probe_command(path: str, extension: str) -> list:
    return [
        'ffprobe', '-v', 'error', '-hide_banner', '-print_format', 'json', '-show_format', '-show_streams',
        '-protocol_whitelist', 'file', '-f', DEMUXERS[_family(extension)], '-i', path,
    ]


def parse_probe(document: dict, extension: str) -> dict:
    """Turns ffprobe's JSON into the few facts that matter, or raises VideoRejected. Pure, so it can be tested with canned
    output on any machine."""
    names = set((document.get('format') or {}).get('format_name', '').split(','))
    if not names & set(DEMUXERS[_family(extension)].split(',')):
        raise VideoRejected(Constants.video_unreadable)
    streams = document.get('streams') or []
    video = next((s for s in streams if s.get('codec_type') == 'video' and not (s.get('disposition') or {}).get('attached_pic')), None)
    if video is None:
        raise VideoRejected(Constants.video_unreadable)
    width, height = int(video.get('width') or 0), int(video.get('height') or 0)
    if not (0 < width <= MAX_SIDE_PIXELS and 0 < height <= MAX_SIDE_PIXELS):
        raise VideoRejected(Constants.video_unreadable)
    try:
        duration = float((document.get('format') or {}).get('duration') or video.get('duration') or 0)
    except (TypeError, ValueError):
        duration = 0
    if duration <= 0:
        raise VideoRejected(Constants.video_unreadable)
    if duration > Configurations.video_max_seconds + 1:                      # a second of slack for rounding
        raise VideoRejected(Constants.video_too_long.format(seconds=Configurations.video_max_seconds))
    return {
        'width': width, 'height': height, 'duration': duration, 'video_codec': video.get('codec_name'),
        'has_audio': any(s.get('codec_type') == 'audio' for s in streams), 'format_names': sorted(names),
    }


def inspect(path: str, extension: str) -> dict:
    """A quick look (headers only) at an uploaded file. Safe to call while the upload request is open."""
    result = _run(probe_command(path, extension), Configurations.video_probe_timeout_seconds)
    if result.returncode != 0:
        raise VideoRejected(Constants.video_unreadable)
    try:
        document = json.loads(result.stdout or '{}')
    except ValueError:
        raise VideoRejected(Constants.video_unreadable)
    return parse_probe(document, extension)


def transcode_command(source: str, extension: str, target: str, has_audio: bool) -> list:
    short = Configurations.video_short_side_px
    # Bring the SHORT side down to at most `short` (never up), keep the proportions, and keep both sides even for H.264.
    scale = f"scale='if(gt(iw,ih),-2,min({short},iw))':'if(gt(iw,ih),min({short},ih),-2)'"
    command = [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
        '-protocol_whitelist', 'file', '-f', DEMUXERS[_family(extension)], '-i', source,
        '-map', '0:v:0',
    ]
    if has_audio:
        command += ['-map', '0:a:0']
    command += [
        '-t', str(Configurations.video_max_seconds + 1),
        '-vf', scale + ',format=yuv420p',
        '-c:v', 'libx264', '-preset', Configurations.video_preset, '-crf', str(Configurations.video_crf),
        '-profile:v', 'high', '-threads', str(Configurations.video_threads),
    ]
    if has_audio:
        command += ['-c:a', 'aac', '-b:a', f'{Configurations.video_audio_kbps}k', '-ac', '2']
    command += ['-map_metadata', '-1', '-map_chapters', '-1', '-sn', '-dn', '-movflags', '+faststart', '-f', 'mp4', target]
    return command


def poster_command(video: str, at_seconds: float, target: str) -> list:
    return [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-protocol_whitelist', 'file',
        '-ss', f'{at_seconds:.2f}', '-i', video, '-frames:v', '1', '-q:v', '3', target,
    ]


def transcode(source: str, extension: str, workdir: str) -> dict:
    """Shrinks the video into workdir and checks what came out. Returns the facts about the result, or raises
    VideoRejected (the file is not a usable video) / VideoProcessingError (ffmpeg failed)."""
    facts = inspect(source, extension)
    output = os.path.join(workdir, 'video.mp4')
    result = _run(transcode_command(source, extension, output, facts['has_audio']), Configurations.video_transcode_timeout_seconds)
    if result.returncode != 0 or not os.path.exists(output) or os.path.getsize(output) == 0:
        raise VideoProcessingError(f'ffmpeg exited {result.returncode}: {(result.stderr or "")[-500:]}')
    produced = inspect(output, '.mp4')
    if produced['video_codec'] != 'h264':
        raise VideoProcessingError(f"output is {produced['video_codec']}, not h264")
    if abs(produced['duration'] - min(facts['duration'], Configurations.video_max_seconds + 1)) > 2:
        raise VideoProcessingError('output length does not match the input')
    poster = os.path.join(workdir, 'poster.jpg')
    result = _run(poster_command(output, min(1.0, produced['duration'] / 2), poster), Configurations.video_probe_timeout_seconds * 3)
    if result.returncode != 0 or not os.path.exists(poster):
        poster = None                                   # a missing poster never fails the video
    return {
        'video_path': output, 'poster_path': poster, 'duration': produced['duration'],
        'width': produced['width'], 'height': produced['height'], 'size_bytes': os.path.getsize(output),
    }
