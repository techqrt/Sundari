"""What /customers/artists/get/ now adds (publicSlug, makeupType, brands, specialities) and the rule that other people only
see portfolio items an admin approved: on the artist page, the public share page and /artists/portfolio/get_all/."""
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from sunndari_apps.artists.models import ArtistProfile, ArtistServiceArea, ArtistSpeciality, PackageInclusion, Portfolio, PricingPackage
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.core.models.service_sub_category import ServiceSubCategory
from tests.test_customers import make_artist, make_category, make_customer, make_package, make_sub_category

DETAIL = '/customers/artists/get/'
PUBLIC = '/public/artists/get/'
LISTING = '/artists/portfolio/get_all/'


class Base(TestCase):

    def setUp(self):
        for name in ('pending', 'approved', 'rejected', 'suspended'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name})
        self.artist_client, _, self.profile = make_artist(phone_number='+919200000101')
        self.category = make_category(name='Makeup')
        self.sub = make_sub_category(category=self.category, name='Bridal')
        self.client_, self.customer = make_customer(phone_number='+919200000102')

    def package(self, makeup_type=None, brands=None, photo='', sub=None, active=True, name='P'):
        package = make_package(self.profile, sub_category=sub or self.sub, price=1000, duration=60, name=name, is_active=active)
        PricingPackage.objects.filter(pk=package.pk).update(makeup_type=makeup_type, brands=brands or [], photo=photo)
        return package

    def item(self, status='approved', **extra):
        fields = {'artist': self.profile, 'file': 'portfolios/a.webp', 'media_type': 'image', 'sub_category': self.sub,
                  'approval_status': ApprovalStatus.objects.get(name=status) if status else None, **extra}
        return Portfolio.objects.create(**fields)

    def detail(self):
        resp = self.client_.get(DETAIL, {'artist_id': self.profile.artist_id})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()['data']

    def listing(self, client):
        resp = client.get(LISTING, {'artist_id': self.profile.artist_id})
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['portfolioId'] for row in resp.json()['data']['data']]

    def public(self):
        slug = ArtistProfile.ensure_public_slug(user_id=self.profile.user_id)
        resp = APIClient().get(PUBLIC, {'slug': slug})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()['data']


class SlugTest(Base):

    def test_an_artist_without_a_share_link_has_a_null_slug_and_reading_creates_none(self):
        self.package()
        self.assertIsNone(self.detail()['profile']['publicSlug'])
        self.assertIsNone(ArtistProfile.objects.get(pk=self.profile.pk).public_slug)

    def test_the_existing_slug_is_returned_unchanged(self):
        self.package()
        slug = self.artist_client.get('/artists/profile/share_link/').data['data']['slug']
        self.assertEqual((self.detail()['profile']['publicSlug'], self.detail()['profile']['publicSlug']), (slug, slug))
        self.assertEqual(ArtistProfile.objects.get(pk=self.profile.pk).public_slug, slug)


class MakeupTypeAndBrandTest(Base):

    def test_an_artist_without_a_package_has_empty_lists(self):
        data = self.detail()
        self.assertEqual((data['packages'], data['makeupType'], data['brands'], data['specialities'], data['serviceAreas'], data['portfolio']),
                         ([], [], [], [], [], []))

    def test_packages_without_makeup_type_brands_or_photo(self):
        self.package()
        self.package(makeup_type='   ')
        data = self.detail()
        self.assertEqual((data['makeupType'], data['brands']), ([], []))
        self.assertEqual([p['photoUrl'] for p in data['packages']], [None, None])

    def test_the_lists_gather_every_package_once_ignoring_capital_letters(self):
        self.package(makeup_type='HD Makeup', brands=['MAC Cosmetics', 'Lakme'])
        self.package(makeup_type='hd makeup ', brands=['mac cosmetics', 'Huda Beauty'])
        self.package(makeup_type='Airbrush Makeup', brands=['Lakmé'])
        data = self.detail()
        self.assertEqual(data['makeupType'], ['Airbrush Makeup', 'HD Makeup'])
        self.assertEqual(data['brands'], ['Huda Beauty', 'Lakme', 'Lakmé', 'MAC Cosmetics'])       # other spellings stay apart

    def test_switched_off_packages_and_services_do_not_count(self):
        off_service = make_sub_category(category=self.category, name='Off')
        off_category = make_sub_category(category=make_category(name='Gone'), name='Under')
        self.package(makeup_type='Shown', brands=['Shown'])
        self.package(makeup_type='Inactive package', brands=['x1'], active=False)
        self.package(makeup_type='Off service', brands=['x2'], sub=off_service)
        self.package(makeup_type='Off category', brands=['x3'], sub=off_category)
        ServiceSubCategory.objects.filter(pk=off_service.pk).update(is_active=False)
        type(off_category.category).objects.filter(pk=off_category.category_id).update(is_active=False)
        data = self.detail()
        self.assertEqual((data['makeupType'], data['brands'], len(data['packages'])), (['Shown'], ['Shown'], 1))

    def test_another_artists_packages_never_leak_in(self):
        self.package(makeup_type='Mine')
        _, _, other = make_artist(phone_number='+919200000103')
        theirs = make_package(other, sub_category=self.sub, price=1000, duration=60)
        PricingPackage.objects.filter(pk=theirs.pk).update(makeup_type='Theirs', brands=['Theirs'])
        data = self.detail()
        self.assertEqual((data['makeupType'], data['brands']), (['Mine'], []))

    def test_each_package_keeps_its_own_photo_as_an_absolute_url_and_its_own_inclusions(self):
        first = self.package(photo='package_photos/one.webp', name='One')
        second = self.package(name='Two')
        third = self.package(photo='package_photos/three.webp', name='Three')
        PackageInclusion.set_for_package(first.pk, ['b-first', 'a-second'])
        PackageInclusion.set_for_package(third.pk, ['only'])
        packages = {p['packageId']: p for p in self.detail()['packages']}
        self.assertTrue(packages[first.pk]['photoUrl'].startswith('http://testserver/'))
        self.assertTrue(packages[first.pk]['photoUrl'].endswith('package_photos/one.webp'))
        self.assertIsNone(packages[second.pk]['photoUrl'])
        self.assertEqual([[i['inclusionText'] for i in packages[p.pk]['inclusions']] for p in (first, second, third)],
                         [['b-first', 'a-second'], [], ['only']])


class SpecialityAndAreaTest(Base):

    def test_specialities_are_the_artists_live_ones_with_names(self):
        second = make_sub_category(category=self.category, name='Party')
        off = make_sub_category(category=self.category, name='Retired')
        for sub in (self.sub, second, off):
            ArtistSpeciality.objects.create(artist=self.profile, sub_category=sub)
        ServiceSubCategory.objects.filter(pk=off.pk).update(is_active=False)
        self.assertEqual(self.detail()['specialities'], [
            {'subCategoryId': self.sub.pk, 'name': 'Bridal'}, {'subCategoryId': second.pk, 'name': 'Party'}])

    def test_service_areas_are_unchanged(self):
        ArtistServiceArea.objects.create(artist=self.profile, city='Pune')
        ArtistServiceArea.objects.create(artist=self.profile, city='Mumbai', travel_charge_type='per_visit', charge_amount=200)
        ArtistServiceArea.objects.create(artist=self.profile, city='Closed', is_active=False)
        self.assertEqual([a['city'] for a in self.detail()['serviceAreas']], ['Pune', 'Mumbai'])


class ApprovedPortfolioTest(Base):

    def mixed(self):
        shown = self.item(sort_order=2)
        also = self.item(sort_order=1)
        for hidden in ({'status': 'pending'}, {'status': 'rejected'}, {'status': 'suspended'}, {'status': None},
                       {'is_active': False}, {'is_work_sample': True}, {'processing_status': 'processing'}):
            self.item(**hidden)
        return [also.pk, shown.pk]

    def test_all_three_places_show_only_approved_items_in_the_artists_order(self):
        wanted = self.mixed()
        self.package()
        self.assertEqual([r['portfolioId'] for r in self.detail()['portfolio']], wanted)
        self.assertEqual(self.listing(self.client_), wanted)
        other_artist, _, _ = make_artist(phone_number='+919200000104')
        self.assertEqual(self.listing(other_artist), wanted)
        self.assertEqual(len(self.public()['portfolio']), 2)

    def test_the_owner_still_sees_everything_with_its_status(self):
        self.mixed()
        rows = self.artist_client.get(LISTING).data['data']['data']
        self.assertEqual(len(rows), 9)
        self.assertEqual(len(self.listing(self.artist_client)), 9)
        self.assertIn(ApprovalStatus.objects.get(name='rejected').pk, {r['approvalStatusId'] for r in rows})

    def test_nothing_approved_means_empty_lists_not_errors(self):
        self.item('pending')
        self.package()
        self.assertEqual((self.detail()['portfolio'], self.listing(self.client_), self.public()['portfolio']), ([], [], []))

    def test_a_filter_or_search_cannot_bring_back_unapproved_items(self):
        self.item('pending', caption='secret')
        pending_id = ApprovalStatus.objects.get(name='pending').pk
        for params in ({'filter_key': 'approvalStatusId', 'filter_value': str(pending_id)}, {'search_key': 'secret'}):
            resp = self.client_.get(LISTING, {'artist_id': self.profile.artist_id, **params})
            self.assertEqual((resp.status_code, resp.data['data']['data']), (200, []), params)

    def test_pages_count_only_what_can_be_seen(self):
        for _ in range(3):
            self.item()
        for _ in range(4):
            self.item('pending')
        resp = self.client_.get(LISTING, {'artist_id': self.profile.artist_id, 'limit': 2, 'page_num': 2})
        self.assertEqual((len(resp.data['data']['data']), resp.data['data']['totalPage']), (1, 2))

    def test_approving_in_admin_makes_an_upload_visible(self):
        item = self.item('pending')
        self.assertEqual(self.listing(self.client_), [])
        Portfolio.set_approval(item.pk, ApprovalStatus.objects.get(name='approved').pk)
        self.assertEqual(self.listing(self.client_), [item.pk])


class QueryCountTest(Base):

    def test_more_packages_and_items_do_not_cost_more_queries(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.detail()
            return len(ctx)
        ArtistSpeciality.objects.create(artist=self.profile, sub_category=self.sub)
        PackageInclusion.set_for_package(self.package(makeup_type='HD', brands=['A']).pk, ['x'])
        self.item()
        one = count()
        for i in range(6):
            PackageInclusion.set_for_package(self.package(makeup_type=f'T{i}', brands=[f'B{i}']).pk, ['x', 'y'])
            self.item()
        self.assertEqual(count(), one)
