"""Records the real request and response of the customer artist page and the portfolio views into
docs/tools/artist_details_examples.json, which build_artist_details_guide.py turns into the app guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_artist_details_examples
"""
import json
import os

from rest_framework.test import APIClient

from sunndari_apps.artists.models import ArtistServiceArea, ArtistSpeciality, PackageInclusion
from tests import collect_round_examples as recorder
from tests.test_artist_details_extension import Base, DETAIL, LISTING, PUBLIC
from tests.test_customers import make_artist, make_sub_category

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'artist_details_examples.json')


class CollectArtistDetailsExamples(Base):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        recorder.CALLS.clear()
        for method in ('get', 'post', 'put', 'delete'):
            recorder._record(method)

    @classmethod
    def tearDownClass(cls):
        for method, original in recorder._ORIGINALS.items():
            setattr(APIClient, method, original)
        with open(OUT, 'w', encoding='utf-8') as handle:
            json.dump(recorder.CALLS, handle, indent=1, ensure_ascii=False, default=str)
        print(f'RECORDED {len(recorder.CALLS)} calls -> {OUT}')
        super().tearDownClass()

    def test_collect(self):
        second = make_sub_category(category=self.category, name='HD Makeup')
        package = self.package(makeup_type='HD Makeup', brands=['MAC Cosmetics', 'Huda Beauty'], photo='package_photos/bridal.webp', name='Bridal')
        PackageInclusion.set_for_package(package.pk, ['Hair styling', 'Draping'])
        self.package(makeup_type='Matte Makeup', brands=['mac cosmetics', 'Kay Beauty'], name='Party', sub=second)
        for sub in (self.sub, second):
            ArtistSpeciality.objects.create(artist=self.profile, sub_category=sub)
        ArtistServiceArea.objects.create(artist=self.profile, city='Lucknow')
        self.item(caption='Bridal look', sort_order=1)
        self.item('pending', caption='Waiting for review', sort_order=2)
        self.client_.get(DETAIL, {'artist_id': self.profile.artist_id})                      # 1: no share link yet
        slug = self.artist_client.get('/artists/profile/share_link/').data['data']['slug']
        self.client_.get(DETAIL, {'artist_id': self.profile.artist_id})                      # 2: with a share link
        _, _, bare = make_artist(phone_number='+919200000105', name='New Artist')
        self.client_.get(DETAIL, {'artist_id': bare.artist_id})                              # 3: nothing added yet
        self.client_.get(LISTING, {'artist_id': self.profile.artist_id})                     # someone else
        self.artist_client.get(LISTING)                                                      # the owner
        APIClient().get(PUBLIC, {'slug': slug})
