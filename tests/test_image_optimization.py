"""R2: photos (profile, cover, package, portfolio) are accepted at phone-original size and stored as small WebP files.

Every claim here is checked on the file that is actually stored: its real format (read from the bytes, not the name), its
size against the upload, its dimensions, and what metadata is left in it."""
import io
from unittest.mock import patch

import numpy as np
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from PIL import Image, features

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, Portfolio, PricingPackage
from sunndari_apps.common.uploads import optimize_image, process_uploaded_image
from tests.test_artists import make_authenticated_client, make_image_bytes, make_sub_category
from tests.test_customers import make_package

PHOTO_URL = '/artists/profile/photo/upload/'
PORTFOLIO_URL = '/artists/portfolio/create/'
PACKAGE_PHOTO_URL = '/artists/packages/photo/upload/'
DOCUMENT_URL = '/artists/documents/create/'


def noisy_jpeg(width=4000, height=3000, quality=92, exif=None):
    """A phone-sized photo: random noise does not compress, so the file is far over the old 5 MB limit."""
    array = np.random.default_rng(7).integers(0, 256, (height, width, 3), dtype=np.uint8)
    buffer = io.BytesIO()
    kwargs = {'exif': exif} if exif is not None else {}
    Image.fromarray(array).save(buffer, format='JPEG', quality=quality, **kwargs)
    return buffer.getvalue()


def smooth_image(width, height, image_format='JPEG', mode='RGB', **save):
    """A cheap image of any size: a gradient compresses to almost nothing."""
    gradient = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    image = Image.fromarray(gradient).convert(mode)
    buffer = io.BytesIO()
    image.save(buffer, format=image_format, **save)
    return buffer.getvalue()


def upload(name, data, content_type='image/jpeg'):
    return SimpleUploadedFile(name, data, content_type=content_type)


def read_stored(field_file):
    field_file.open('rb')
    try:
        return field_file.read()
    finally:
        field_file.close()


def kind_of(data):
    with Image.open(io.BytesIO(data)) as image:
        return image.format


class ImageOptimizationBase(TestCase):

    def setUp(self):
        self.client_, self.user = make_authenticated_client(phone_number='+919800130001')
        self.profile = ArtistProfile.objects.get(user_id=self.user.user_id)
        self.sub = make_sub_category()

    def put_photo(self, **files):
        return self.client_.put(PHOTO_URL, files, format='multipart')

    def stored_profile_photo(self):
        self.profile.refresh_from_db()
        return read_stored(self.profile.profile_photo)


class PhotoOptimizationTest(ImageOptimizationBase):

    def test_a_phone_sized_photo_over_the_old_limit_is_accepted_and_stored_as_a_much_smaller_webp(self):
        original = noisy_jpeg()
        self.assertGreater(len(original), 5 * 1024 * 1024)                   # beyond the previous 5 MB wall
        response = self.put_photo(profile_photo=upload('IMG_0001.jpg', original))
        self.assertEqual(response.status_code, 200, response.content)
        stored = self.stored_profile_photo()
        self.assertEqual(stored[:4], b'RIFF')                                 # a real WebP, read from the bytes
        self.assertEqual(stored[8:12], b'WEBP')
        self.assertEqual(kind_of(stored), 'WEBP')
        self.assertLess(len(stored), len(original))
        self.assertTrue(self.profile.profile_photo.name.endswith('.webp'))
        with Image.open(io.BytesIO(stored)) as image:
            self.assertEqual(image.size, (4000, 3000))                       # a phone photo is not resized

    def test_it_is_accepted_whatever_the_name_of_a_real_image(self):
        for name, data, kind in (('a.jpg', make_image_bytes('JPEG'), 'image/jpeg'), ('b.jpeg', make_image_bytes('JPEG'), 'image/jpeg'),
                                 ('c.png', make_image_bytes('PNG'), 'image/png'), ('d.webp', make_image_bytes('WEBP'), 'image/webp')):
            response = self.put_photo(profile_photo=upload(name, data, kind))
            self.assertEqual(response.status_code, 200, (name, response.content))
            self.assertEqual(kind_of(self.stored_profile_photo()), 'WEBP', name)

    def test_cover_photo_and_both_at_once(self):
        response = self.put_photo(profile_photo=upload('p.jpg', make_image_bytes('JPEG')), cover_photo=upload('c.png', make_image_bytes('PNG'), 'image/png'))
        self.assertEqual(response.status_code, 200, response.content)
        self.profile.refresh_from_db()
        for field in (self.profile.profile_photo, self.profile.cover_photo):
            self.assertEqual(kind_of(read_stored(field)), 'WEBP')

    def test_an_image_bigger_than_the_longest_side_is_made_smaller_with_the_same_proportions(self):
        wide = smooth_image(8300, 1000)                                      # also exercises the reduced-size JPEG decode
        self.assertEqual(self.put_photo(profile_photo=upload('wide.jpg', wide)).status_code, 200)
        with Image.open(io.BytesIO(self.stored_profile_photo())) as image:
            self.assertEqual(max(image.size), Configurations.image_max_side_px)
            self.assertAlmostEqual(image.width / image.height, 8300 / 1000, delta=0.05 * (8300 / 1000))
        tall_png = smooth_image(2000, 6000, 'PNG')                           # no reduced decode for PNG: full resize
        self.assertEqual(self.put_photo(profile_photo=upload('tall.png', tall_png, 'image/png')).status_code, 200)
        with Image.open(io.BytesIO(self.stored_profile_photo())) as image:
            self.assertEqual(image.height, Configurations.image_max_side_px)
            self.assertAlmostEqual(image.width / image.height, 2000 / 6000, delta=0.002)

    def test_an_image_that_is_not_bigger_than_the_limit_keeps_its_exact_dimensions(self):
        for width, height in ((4096, 100), (100, 4096), (1, 1), (3999, 2999)):
            self.assertEqual(self.put_photo(profile_photo=upload('x.png', smooth_image(width, height, 'PNG'), 'image/png')).status_code, 200)
            with Image.open(io.BytesIO(self.stored_profile_photo())) as image:
                self.assertEqual(image.size, (width, height))

    def test_the_phones_rotation_is_applied_and_the_gps_position_is_removed(self):
        exif = Image.Exif()
        exif[0x0112] = 6                                                     # "rotate 90 degrees": the photo was taken sideways
        exif[0x010F] = 'PrivateCameraMaker'
        gps = exif.get_ifd(0x8825)
        gps[1], gps[2], gps[3], gps[4] = 'N', (26.0, 50.0, 48.0), 'E', (80.0, 56.0, 46.0)
        original = smooth_image(400, 300, exif=exif)
        with Image.open(io.BytesIO(original)) as probe:
            self.assertTrue(probe.getexif().get_ifd(0x8825))                 # the test file really carries a position
        self.assertEqual(self.put_photo(profile_photo=upload('sideways.jpg', original)).status_code, 200)
        stored = self.stored_profile_photo()
        with Image.open(io.BytesIO(stored)) as image:
            self.assertEqual(image.size, (300, 400))                         # turned upright
            self.assertEqual(dict(image.getexif()), {})                      # no camera or position data left
            self.assertEqual(image.info.get('exif'), None)
        self.assertNotIn(b'PrivateCameraMaker', stored)

    def test_transparency_is_kept(self):
        image = Image.new('RGBA', (64, 64), (255, 0, 0, 0))
        image.putpixel((10, 10), (0, 255, 0, 255))
        buffer = io.BytesIO()
        image.save(buffer, format='PNG')
        self.assertEqual(self.put_photo(profile_photo=upload('logo.png', buffer.getvalue(), 'image/png')).status_code, 200)
        with Image.open(io.BytesIO(self.stored_profile_photo())) as stored:
            self.assertEqual(stored.mode, 'RGBA')
            self.assertEqual(stored.getpixel((0, 0))[3], 0)                  # still see-through
            self.assertEqual(stored.getpixel((10, 10))[3], 255)

    def test_a_palette_png_with_transparency_keeps_it(self):
        image = Image.new('P', (32, 32), 0)
        image.putpalette([255, 0, 0, 0, 255, 0] + [0] * 250)
        buffer = io.BytesIO()
        image.save(buffer, format='PNG', transparency=0)
        self.assertEqual(self.put_photo(profile_photo=upload('p.png', buffer.getvalue(), 'image/png')).status_code, 200)
        with Image.open(io.BytesIO(self.stored_profile_photo())) as stored:
            self.assertEqual(stored.mode, 'RGBA')
            self.assertEqual(stored.getpixel((0, 0))[3], 0)

    def test_a_greyscale_image_is_stored(self):
        buffer = io.BytesIO()
        Image.new('L', (50, 50), 128).save(buffer, format='PNG')
        self.assertEqual(self.put_photo(profile_photo=upload('g.png', buffer.getvalue(), 'image/png')).status_code, 200)
        self.assertEqual(kind_of(self.stored_profile_photo()), 'WEBP')

    def test_colour_is_not_visibly_changed(self):
        flat = Image.new('RGB', (64, 64), (200, 100, 50))
        buffer = io.BytesIO()
        flat.save(buffer, format='PNG')
        self.put_photo(profile_photo=upload('c.png', buffer.getvalue(), 'image/png'))
        with Image.open(io.BytesIO(self.stored_profile_photo())) as stored:
            r, g, b = stored.convert('RGB').getpixel((32, 32))
            self.assertLess(abs(r - 200) + abs(g - 100) + abs(b - 50), 12)

    def test_an_unreadable_colour_profile_does_not_break_the_upload(self):
        buffer = io.BytesIO()
        Image.new('RGB', (40, 40), (10, 20, 30)).save(buffer, format='JPEG', icc_profile=b'not a real icc profile')
        self.assertEqual(self.put_photo(profile_photo=upload('i.jpg', buffer.getvalue())).status_code, 200)

    def test_a_tagged_colour_profile_is_converted_to_srgb_before_it_is_dropped(self):
        from PIL import ImageCms
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()
        buffer = io.BytesIO()
        Image.new('RGB', (40, 40), (10, 20, 30)).save(buffer, format='JPEG', icc_profile=profile)
        with patch('sunndari_apps.common.uploads.ImageCms.profileToProfile', wraps=ImageCms.profileToProfile) as convert:
            self.assertEqual(self.put_photo(profile_photo=upload('tagged.jpg', buffer.getvalue())).status_code, 200)
        self.assertEqual(convert.call_count, 1)
        with Image.open(io.BytesIO(self.stored_profile_photo())) as stored:
            self.assertNotIn('icc_profile', stored.info)                    # converted, then not carried along
        untagged = io.BytesIO()
        Image.new('RGB', (40, 40), (10, 20, 30)).save(untagged, format='JPEG')
        with patch('sunndari_apps.common.uploads.ImageCms.profileToProfile') as convert:
            self.put_photo(profile_photo=upload('plain.jpg', untagged.getvalue()))
        self.assertEqual(convert.call_count, 0)                            # no tag, nothing to convert

    def test_a_very_wide_jpeg_is_decoded_at_reduced_size_but_an_ordinary_one_is_not(self):
        from PIL import JpegImagePlugin
        original_draft = JpegImagePlugin.JpegImageFile.draft
        with patch.object(JpegImagePlugin.JpegImageFile, 'draft', autospec=True, side_effect=original_draft) as draft:
            self.put_photo(profile_photo=upload('wide.jpg', smooth_image(8300, 1000)))
            used_for_the_wide_one = draft.call_count
            self.assertGreaterEqual(used_for_the_wide_one, 1)                 # Pillow's own shrink may ask for it too
            self.put_photo(profile_photo=upload('normal.jpg', smooth_image(3000, 2000)))
            self.assertEqual(draft.call_count, used_for_the_wide_one)         # unchanged: not used for a photo kept at full size

    def test_data_hidden_after_the_image_is_not_stored(self):
        polyglot = make_image_bytes('JPEG') + b'<?php system($_GET["c"]); ?>' + b'MZ' * 50
        self.assertEqual(self.put_photo(profile_photo=upload('shell.jpg', polyglot)).status_code, 200)
        stored = self.stored_profile_photo()
        self.assertNotIn(b'<?php', stored)
        self.assertEqual(kind_of(stored), 'WEBP')

    def test_a_replacement_photo_replaces_the_stored_file(self):
        self.put_photo(profile_photo=upload('a.jpg', make_image_bytes('JPEG')))
        first = self.profile.__class__.objects.get(pk=self.profile.pk).profile_photo.name
        self.put_photo(profile_photo=upload('b.jpg', make_image_bytes('JPEG')))
        self.assertNotEqual(ArtistProfile.objects.get(pk=self.profile.pk).profile_photo.name, first)


class RefusedImagesTest(ImageOptimizationBase):

    def refused(self, name, data, content_type='image/jpeg', expect=None):
        response = self.put_photo(profile_photo=upload(name, data, content_type))
        self.assertEqual(response.status_code, 400, (name, response.content))
        if expect:
            self.assertIn(expect, response.json()['message'], name)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.profile_photo, name)                    # nothing was stored
        return response

    def test_a_truncated_or_corrupted_photo_is_refused_cleanly(self):
        good = noisy_jpeg(800, 600)
        self.refused('cut.jpg', good[: len(good) // 2], expect=Constants.upload_invalid_image)
        self.refused('head.jpg', good[:200], expect=Constants.upload_invalid_image)
        corrupted = bytearray(good)
        for i in range(2000, 2600):
            corrupted[i] = 0
        response = self.put_photo(profile_photo=upload('damaged.jpg', bytes(corrupted)))
        self.assertLess(response.status_code, 500)                            # a damaged middle is refused or repaired, never a crash

    def test_files_that_are_not_images_are_refused(self):
        self.refused('empty.jpg', b'', expect=Constants.upload_empty)
        self.refused('text.jpg', b'hello world, not an image')
        self.refused('page.png', b'<html><script>alert(1)</script></html>', 'image/png')
        self.refused('random.jpg', bytes(range(256)) * 40)
        self.refused('anim.gif', self._gif(), 'image/gif')
        self.refused('vector.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>', 'image/svg+xml')
        self.refused('scan.bmp', self._other('BMP'), 'image/bmp')
        self.refused('scan.tiff', self._other('TIFF'), 'image/tiff')

    def _gif(self):
        buffer = io.BytesIO()
        Image.new('RGB', (10, 10)).save(buffer, format='GIF')
        return buffer.getvalue()

    def _other(self, image_format):
        buffer = io.BytesIO()
        Image.new('RGB', (10, 10)).save(buffer, format=image_format)
        return buffer.getvalue()

    def test_the_name_must_match_the_real_format(self):
        self.refused('really_a_jpeg.png', make_image_bytes('JPEG'), 'image/png')
        self.refused('really_a_png.jpg', make_image_bytes('PNG'), 'image/jpeg')
        self.refused('noextension', make_image_bytes('PNG'), 'image/png')

    def test_a_file_over_the_input_limit_is_refused_with_the_new_limit_in_the_message(self):
        limit = Configurations.image_input_max_mb * 1024 * 1024
        data = make_image_bytes('PNG') + b'0' * (limit + 1)
        self.refused('huge.png', data, 'image/png', expect=f'{Configurations.image_input_max_mb} MB maximum')

    def test_a_file_just_under_the_input_limit_is_accepted(self):
        limit = Configurations.image_input_max_mb * 1024 * 1024
        data = make_image_bytes('PNG') + b'0' * (limit - len(make_image_bytes('PNG')) - 10)
        response = self.put_photo(profile_photo=upload('big.png', data, 'image/png'))
        self.assertEqual(response.status_code, 200, response.content)

    def test_an_image_with_too_many_pixels_is_refused_before_it_is_decoded(self):
        side = int((Configurations.image_max_megapixels * 1_000_000) ** 0.5) + 50
        data = smooth_image(side, side, 'PNG')                                # tiny file, enormous picture
        self.assertLess(len(data), 5 * 1024 * 1024)
        self.refused('bomb.png', data, 'image/png', expect='megapixels')

    def test_a_decompression_bomb_is_refused(self):
        data = smooth_image(30000, 30000, 'PNG')                              # about 900 megapixels, a few KB
        self.refused('bomb2.png', data, 'image/png')

    def test_a_failure_while_re_encoding_is_a_clean_refusal_not_a_server_error(self):
        with patch('sunndari_apps.common.uploads.optimize_image', side_effect=MemoryError('simulated')):
            self.refused('x.jpg', make_image_bytes('JPEG'), expect=Constants.upload_invalid_image)


class OtherPlacesTest(ImageOptimizationBase):

    def create_portfolio(self, data, name='work.jpg', **extra):
        return self.client_.post(PORTFOLIO_URL, {
            'media_type': 'image', 'sub_category_id': self.sub.sub_category_id, 'file': upload(name, data), **extra,
        }, format='multipart')

    def test_portfolio_images_are_optimised_too(self):
        original = noisy_jpeg(3000, 2000)
        response = self.create_portfolio(original)
        self.assertEqual(response.status_code, 201, response.content)
        item = Portfolio.objects.get()
        stored = read_stored(item.file)
        self.assertEqual(kind_of(stored), 'WEBP')
        self.assertLess(len(stored), len(original))
        self.assertTrue(item.file.name.endswith('.webp'))

    def test_a_work_sample_is_optimised_and_the_caps_are_unchanged(self):
        for i in range(5):
            self.assertEqual(self.create_portfolio(make_image_bytes('JPEG'), is_work_sample='true').status_code, 201)
        self.assertEqual(self.create_portfolio(make_image_bytes('JPEG'), is_work_sample='true').status_code, 400)
        self.assertEqual(kind_of(read_stored(Portfolio.objects.first().file)), 'WEBP')

    def test_a_portfolio_video_is_stored_exactly_as_uploaded(self):
        video = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 200
        response = self.client_.post(PORTFOLIO_URL, {
            'media_type': 'video', 'sub_category_id': self.sub.sub_category_id,
            'file': upload('clip.mp4', video, 'video/mp4'),
        }, format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(read_stored(Portfolio.objects.get().file), video)

    def test_package_photos_are_optimised(self):
        profile = self.profile
        package = make_package(profile, sub_category=self.sub, price=1000, duration=60)
        response = self.client_.put(PACKAGE_PHOTO_URL, {
            'package_id': package.package_id, 'photo': upload('p.png', noisy_jpeg(2000, 1500))}, format='multipart')
        self.assertEqual(response.status_code, 400)                          # the name says PNG, the bytes are a JPEG
        response = self.client_.put(PACKAGE_PHOTO_URL, {
            'package_id': package.package_id, 'photo': upload('p.jpg', noisy_jpeg(2000, 1500))}, format='multipart')
        self.assertEqual(response.status_code, 200, response.content)
        stored = read_stored(PricingPackage.objects.get(package_id=package.package_id).photo)
        self.assertEqual(kind_of(stored), 'WEBP')

    def test_identity_documents_are_deliberately_left_untouched(self):
        png = make_image_bytes('PNG')
        response = self.client_.post(DOCUMENT_URL, {
            'document_type': 'id_proof', 'id_type': 'passport', 'document_number': 'K1234567', 'file': upload('id.png', png, 'image/png'),
        }, format='multipart')
        self.assertEqual(response.status_code, 201, response.content)
        from sunndari_apps.artists.models import ArtistDocument
        document = ArtistDocument.objects.get()
        self.assertEqual(read_stored(document.file), png)                     # byte for byte, still a PNG
        self.assertEqual(kind_of(read_stored(document.file)), 'PNG')

    def test_documents_keep_the_five_megabyte_limit(self):
        data = make_image_bytes('PNG') + b'0' * (5 * 1024 * 1024 + 1)
        response = self.client_.post(DOCUMENT_URL, {
            'document_type': 'id_proof', 'id_type': 'passport', 'document_number': 'K1234567', 'file': upload('big.png', data, 'image/png'),
        }, format='multipart')
        self.assertEqual(response.status_code, 400)

    def test_another_role_cannot_upload_artist_photos(self):
        from tests.test_customers import make_customer
        customer, _ = make_customer(phone_number='+919800130099')
        response = customer.put(PHOTO_URL, {'profile_photo': upload('a.jpg', make_image_bytes('JPEG'))}, format='multipart')
        self.assertEqual(response.status_code, 400)


class OutputFormatTest(ImageOptimizationBase):

    @staticmethod
    def avif_available():
        return features.check('avif')

    def test_avif_can_be_switched_on_and_then_really_is_avif(self):
        if not self.avif_available():
            self.skipTest('this Pillow build cannot write AVIF')
        original = noisy_jpeg(1600, 1200)
        with patch.object(Configurations, 'image_output_format', 'AVIF'):
            self.assertEqual(self.put_photo(profile_photo=upload('p.jpg', original)).status_code, 200)
        stored = self.stored_profile_photo()
        self.assertEqual(stored[4:12], b'ftypavif')                            # a real AVIF container
        self.assertEqual(kind_of(stored), 'AVIF')
        self.assertLess(len(stored), len(original))
        self.assertTrue(self.profile.profile_photo.name.endswith('.avif'))

    def test_avif_requested_but_not_available_falls_back_to_webp(self):
        with patch.object(Configurations, 'image_output_format', 'AVIF'), patch('sunndari_apps.common.uploads.features.check', return_value=False):
            result = optimize_image(upload('p.jpg', make_image_bytes('JPEG')))
        self.assertTrue(result.name.endswith('.webp'))
        self.assertEqual(kind_of(result.read()), 'WEBP')

    def test_the_default_is_webp(self):
        self.assertEqual(Configurations.image_output_format, 'WEBP')

    def test_an_avif_photo_from_a_phone_is_accepted_when_this_server_can_read_it(self):
        if not self.avif_available():
            self.skipTest('this Pillow build cannot read AVIF')
        buffer = io.BytesIO()
        Image.new('RGB', (64, 64), (10, 200, 30)).save(buffer, format='AVIF')
        response = self.put_photo(profile_photo=upload('phone.avif', buffer.getvalue(), 'image/avif'))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(kind_of(self.stored_profile_photo()), 'WEBP')

    def test_the_quality_setting_changes_the_size(self):
        data = noisy_jpeg(1200, 900)
        with patch.object(Configurations, 'image_quality', 30):
            low = len(optimize_image(upload('p.jpg', data)).read())
        with patch.object(Configurations, 'image_quality', 95):
            high = len(optimize_image(upload('p.jpg', data)).read())
        self.assertLess(low, high)

    def test_process_uploaded_image_leaves_the_upload_readable_for_the_caller(self):
        file = upload('p.jpg', make_image_bytes('JPEG'))
        process_uploaded_image(file)
        self.assertEqual(file.tell(), 0)
