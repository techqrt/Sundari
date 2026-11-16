import io
import logging
import os
from urllib.parse import urlsplit

from django.core.files.base import ContentFile
from PIL import Image, ImageCms, ImageOps, features

from sunndari.config import Configurations
from sunndari.constants import Constants

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024

# Pillow format name -> extensions that are acceptable for it
IMAGE_FORMATS = {
    'JPEG': ('.jpg', '.jpeg'),
    'PNG': ('.png',),
    'WEBP': ('.webp',),
}
if features.check('avif'):            # newer Android phones save AVIF; accepted where this server can decode it
    IMAGE_FORMATS['AVIF'] = ('.avif',)
VIDEO_EXTENSIONS = ('.mp4', '.mov', '.webm')

# Extension -> the only Content-Type we ever serve a stored upload with.
SAFE_CONTENT_TYPES = {
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
    '.webp': 'image/webp', '.avif': 'image/avif', '.pdf': 'application/pdf',
}


def _extension(file) -> str:
    return os.path.splitext(file.name or '')[1].lower()


def _check_size(file, max_bytes: int) -> None:
    if file.size is None or file.size <= 0:
        raise ValueError(Constants.upload_empty)
    if file.size > max_bytes:
        raise ValueError(f'{Constants.upload_too_large} ({max_bytes // (1024 * 1024)} MB maximum)')


def validate_image(file, max_bytes: int = MAX_IMAGE_BYTES) -> None:
    """Accepts only real JPEG/PNG/WEBP images: the bytes must decode as an image whose
    detected format matches the file extension — the client-supplied Content-Type and
    file name alone are never trusted."""
    _check_size(file, max_bytes)
    extension = _extension(file)
    try:
        file.seek(0)
        with Image.open(file) as image:
            detected = image.format
            image.verify()
    except Exception:
        raise ValueError(Constants.upload_invalid_image)
    finally:
        file.seek(0)
    if detected not in IMAGE_FORMATS or extension not in IMAGE_FORMATS[detected]:
        raise ValueError(Constants.upload_invalid_image)


def optimize_image(file) -> ContentFile:
    """Takes a validated image and returns the file to store: a re-encoded WebP (or AVIF, see Configurations) with
    the aspect ratio kept, the phone's rotation applied, and all metadata (GPS position, camera and owner details)
    removed. Re-encoding also drops anything hidden after the image data. Only an image longer than
    Configurations.image_max_side_px is made smaller; photos from phones are not resized.

    Memory is kept in check on purpose, because a picture of 50 megapixels is 150 to 200 MB once decoded and every full-size
    copy adds that again. The pixel count is read from the header and refused above the limit before anything is decoded;
    a large JPEG is decoded at reduced size (Pillow's draft mode); and a large picture is SHRUNK FIRST, in place, so that
    the rotation, the colour conversion and the encoding all work on the small version and never on a second full-size
    copy. A 59-megapixel PNG used about 630 MB extra when those steps came first; it now stays close to its own size."""
    max_side = Configurations.image_max_side_px
    file.seek(0)
    with Image.open(file) as image:
        if image.width * image.height > Configurations.image_max_megapixels * 1_000_000:
            raise ValueError(Constants.upload_image_dimensions.format(megapixels=Configurations.image_max_megapixels))
        if image.format == 'JPEG' and max(image.size) > max_side * 2:
            image.draft('RGB', (max_side, max_side))              # decode at 1/2, 1/4 or 1/8 size straight from the JPEG
        profile = image.info.get('icc_profile')
        orientation = image.getexif().get(0x0112, 1)
        has_alpha = image.mode in ('RGBA', 'LA', 'PA') or (image.mode == 'P' and 'transparency' in image.info)
        if image.mode not in ('RGB', 'RGBA', 'L', 'LA', 'CMYK'):
            image = image.convert('RGBA' if has_alpha else 'RGB')   # palette and other modes do not resize well
        if max(image.size) > max_side:
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS, reducing_gap=2.0)   # in place: no second big copy
        if orientation not in (None, 1):
            image = ImageOps.exif_transpose(image)
        target = 'RGBA' if has_alpha else 'RGB'
        if image.mode != target:
            image = image.convert(target)
        if profile:
            image = _to_srgb(image, profile)
        output = io.BytesIO()
        wanted = Configurations.image_output_format.upper()
        if wanted == 'AVIF' and features.check('avif'):
            image.save(output, format='AVIF', quality=60, speed=6)
            extension = '.avif'
        else:
            image.save(output, format='WEBP', quality=Configurations.image_quality, method=4)
            extension = '.webp'
    return ContentFile(output.getvalue(), name=f'image{extension}')


def _to_srgb(image, profile_bytes):
    """Pictures from phones are often tagged Display-P3 or similar; once the tag is dropped they would look flat, so the
    colours are converted to sRGB first. A profile that cannot be read leaves the picture as it is."""
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(profile_bytes))
        return ImageCms.profileToProfile(image, source, ImageCms.createProfile('sRGB'), outputMode=image.mode)
    except Exception:
        return image


def process_uploaded_image(file) -> ContentFile:
    """The one door for photos the apps show (profile, cover, package, portfolio): checks the upload really is an image
    of an allowed kind and not absurdly big, then returns the optimised file to store. Anything that cannot be read, or
    that fails while being re-encoded, is refused with the usual 'not a valid image' message."""
    validate_image(file, max_bytes=Configurations.image_input_max_mb * 1024 * 1024)
    try:
        return optimize_image(file)
    except ValueError:
        raise
    except (OSError, SyntaxError):
        # A cut-off or damaged file: the user's problem, not ours, so no stack trace in the logs.
        logger.info('An uploaded image could not be decoded and was refused')
        raise ValueError(Constants.upload_invalid_image)
    except Exception:
        logger.warning('An uploaded image passed validation but could not be re-encoded', exc_info=True)
        raise ValueError(Constants.upload_invalid_image)
    finally:
        file.seek(0)


def validate_image_or_pdf(file, max_bytes: int = MAX_IMAGE_BYTES) -> None:
    if _extension(file) != '.pdf':
        validate_image(file, max_bytes=max_bytes)
        return
    _check_size(file, max_bytes)
    file.seek(0)
    header = file.read(1024)
    file.seek(0)
    if b'%PDF-' not in header:
        raise ValueError(Constants.upload_invalid_document)


def validate_video(file, max_bytes: int = MAX_VIDEO_BYTES) -> None:
    _check_size(file, max_bytes)
    extension = _extension(file)
    if extension not in VIDEO_EXTENSIONS:
        raise ValueError(Constants.upload_invalid_video)
    file.seek(0)
    header = file.read(12)
    file.seek(0)
    is_isobmff = header[4:8] == b'ftyp'  # mp4 / mov
    is_webm = header[:4] == b'\x1a\x45\xdf\xa3'
    if not ((extension in ('.mp4', '.mov') and is_isobmff) or (extension == '.webm' and is_webm)):
        raise ValueError(Constants.upload_invalid_video)


def validate_portfolio_media(file, media_type: str):
    """Checks a portfolio upload and returns the file to store: images optimised, videos as they are. A video is checked
    by the old strict rules here; when ffmpeg is installed the portfolio view takes the video through
    prepare_portfolio_video instead and never reaches this branch."""
    if media_type == 'video':
        validate_video(file)
        return file
    return process_uploaded_image(file)


def prepare_portfolio_video(file) -> None:
    """The quick checks for a video that will be shrunk in the background (ffmpeg installed): not empty, not over the size
    limit, an allowed kind of file, and ffprobe finds a real video of a sensible length in it. The file is left readable.
    Raises ValueError with a message the artist can act on."""
    from sunndari_apps.common import video as video_tools
    max_bytes = Configurations.video_max_mb * 1024 * 1024
    _check_size(file, max_bytes)
    extension = _extension(file)
    if extension not in video_tools.ALLOWED_EXTENSIONS:
        raise ValueError(Constants.video_unreadable)
    if hasattr(file, 'temporary_file_path'):
        video_tools.inspect(file.temporary_file_path(), extension)
    else:
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=extension) as scratch:
            file.seek(0)
            scratch.write(file.read())
            scratch.flush()
            video_tools.inspect(scratch.name, extension)
    file.seek(0)


def absolute_file_url(model_field, name, present_url: str):
    """Public media URL for a stored file name, made absolute with the host of the request
    being served (None when no file is set)."""
    if not name:
        return None
    parts = urlsplit(present_url or '')
    origin = f'{parts.scheme}://{parts.netloc}' if parts.netloc else ''
    return origin + model_field.storage.url(name)
