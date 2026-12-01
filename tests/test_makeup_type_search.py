"""Makeup types (Regular, HD, Airbrush, Matte…) in artist search and in the customer's service list.

Production shape: the types are live services in their own category ("Makeup Type"), and an artist records the type as text
(makeup_type) on a package that sits under an occasion service (Bridal, Party…). No package lives under the type itself, so
search by the type, and the customer's service list, used to find nothing ("No artists found"). A package now belongs to a
service when it is saved under it OR its makeup_type is the service's name, and a category works through its services."""
from django.test import TestCase

from sunndari_apps.artists.models import PricingPackage
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.service_category import ServiceCategory
from sunndari_apps.core.models.service_sub_category import ServiceSubCategory
from tests.test_customers import make_artist, make_category, make_customer, make_package, make_sub_category

SEARCH = '/customers/artists/search/'
SERVICES = '/core/service-sub-category/get_all/'


class MakeupTypeSearchTest(TestCase):

    def setUp(self):
        self.client, _ = make_customer()
        self.makeup, self.types = make_category('Makeup'), make_category('Makeup Type')
        self.extra = make_category('Additional Services')
        self.bridal, self.party = make_sub_category(self.makeup, 'Bridal Makeup'), make_sub_category(self.makeup, 'Party Makeup')
        self.brow = make_sub_category(self.extra, 'Eyebrow Shaping')
        self.regular, self.hd, self.airbrush, self.matte = (
            make_sub_category(self.types, name) for name in ('Regular Makeup', 'HD Makeup', 'Airbrush Makeup', 'Matte Makeup'))
        self.n = 0
        self.a1 = self.artist('A1', 4.0, [(self.bridal, 5000, 'HD Makeup')])
        self.a2 = self.artist('A2', 4.8, [(self.party, 3000, 'Regular Makeup')])
        self.a3 = self.artist('A3', 3.0, [(self.bridal, 2500, 'hd makeup'), (self.party, 6000, 'Airbrush Makeup')])
        self.a4 = self.artist('A4', 4.5, [(self.bridal, 4000, 'Glam Makeup')])          # free text that is not a type
        self.a5 = self.artist('A5', 3.8, [(self.bridal, 3500, None)])                  # no type at all
        self.a6 = self.artist('A6', 2.0, [(self.brow, 300, 'HD Makeup')])              # typed HD, but not a Makeup package

    def artist(self, name, rating, packages, approved=True):
        self.n += 1
        _, _, profile = make_artist(phone_number=f'+9190000030{self.n:02d}', name=name, approved=approved)
        ArtistProfile.objects.filter(artist_id=profile.artist_id).update(avg_rating=rating, total_reviews=3)
        for index, (sub, price, makeup_type) in enumerate(packages):
            package = make_package(profile, sub, price=price, name=f'{name} {index}')
            PricingPackage.objects.filter(package_id=package.package_id).update(makeup_type=makeup_type)
        return profile

    def search(self, **query):
        resp = self.client.get(SEARCH, query)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['name'] for row in resp.data['data']['data']]

    def services(self, client=None, **query):
        resp = (client or self.client).get(SERVICES, query)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['name'] for row in resp.data['data']['data']]

    # ── search by a makeup type ──────────────────────────────────────────────────────────────────
    def test_each_makeup_type_finds_the_artists_who_typed_it(self):
        self.assertCountEqual(self.search(sub_category_id=self.hd.sub_category_id), ['A1', 'A3', 'A6'])
        self.assertCountEqual(self.search(sub_category_id=self.regular.sub_category_id), ['A2'])
        self.assertCountEqual(self.search(sub_category_id=self.airbrush.sub_category_id), ['A3'])

    def test_a_type_nobody_offers_is_empty_and_the_category_lists_the_types_that_are_offered(self):
        self.assertEqual(self.search(sub_category_id=self.matte.sub_category_id), [])
        self.assertCountEqual(self.search(category_id=self.types.category_id), ['A1', 'A2', 'A3', 'A6'])

    def test_the_type_match_ignores_capital_letters(self):
        self.assertIn('A3', self.search(sub_category_id=self.hd.sub_category_id))            # saved as 'hd makeup'

    def test_free_text_that_is_not_a_type_never_matches_a_type_but_stays_under_its_service(self):
        for sub in (self.regular, self.hd, self.airbrush, self.matte):
            self.assertNotIn('A4', self.search(sub_category_id=sub.sub_category_id))
        self.assertNotIn('A4', self.search(category_id=self.types.category_id))
        self.assertIn('A4', self.search(sub_category_id=self.bridal.sub_category_id))

    # ── category and service together ────────────────────────────────────────────────────────────
    def test_makeup_plus_a_type_needs_one_package_that_is_both(self):
        self.assertCountEqual(self.search(category_id=self.makeup.category_id, sub_category_id=self.hd.sub_category_id), ['A1', 'A3'])
        self.assertCountEqual(self.search(category_id=self.makeup.category_id, sub_category_id=self.regular.sub_category_id), ['A2'])
        self.assertCountEqual(self.search(category_id=self.makeup.category_id, sub_category_id=self.airbrush.sub_category_id), ['A3'])
        # A6's HD package is an eyebrow package: HD yes, Makeup no, so it is left out of the combination.
        self.assertNotIn('A6', self.search(category_id=self.makeup.category_id, sub_category_id=self.hd.sub_category_id))

    def test_the_type_category_plus_a_type_matches_the_same_artists_as_the_type_alone(self):
        self.assertCountEqual(
            self.search(category_id=self.types.category_id, sub_category_id=self.hd.sub_category_id), ['A1', 'A3', 'A6'])

    def test_a_service_in_another_category_is_not_widened_by_the_category(self):
        self.assertEqual(self.search(category_id=self.extra.category_id, sub_category_id=self.bridal.sub_category_id), [])
        self.assertEqual(self.search(category_id=self.makeup.category_id, sub_category_id=self.brow.sub_category_id), [])

    # ── what did not change ──────────────────────────────────────────────────────────────────────
    def test_plain_category_and_service_searches_and_clearing_the_filters_are_as_before(self):
        everyone = ['A1', 'A2', 'A3', 'A4', 'A5', 'A6']
        self.assertCountEqual(self.search(), everyone)
        self.assertCountEqual(self.search(category_id=self.makeup.category_id), ['A1', 'A2', 'A3', 'A4', 'A5'])
        self.assertCountEqual(self.search(category_id=self.extra.category_id), ['A6'])
        self.assertCountEqual(self.search(sub_category_id=self.bridal.sub_category_id), ['A1', 'A3', 'A4', 'A5'])
        self.assertCountEqual(self.search(sub_category_id=self.hd.sub_category_id), ['A1', 'A3', 'A6'])
        self.assertCountEqual(self.search(), everyone)                                          # filters cleared: everyone again

    def test_an_unknown_service_finds_nobody_and_does_not_fail(self):
        self.assertEqual(self.search(sub_category_id=999999), [])
        self.assertEqual(self.search(category_id=999999), [])

    def test_sorting_and_paging_work_with_a_type_filter(self):
        self.assertEqual(self.search(sub_category_id=self.hd.sub_category_id, sort_by='rating', sort_order='desc'), ['A1', 'A3', 'A6'])
        self.assertEqual(self.search(sub_category_id=self.hd.sub_category_id, sort_by='rating', sort_order='asc'), ['A6', 'A3', 'A1'])
        first = self.search(sub_category_id=self.hd.sub_category_id, sort_by='rating', limit=2, page_num=1)
        second = self.search(sub_category_id=self.hd.sub_category_id, sort_by='rating', limit=2, page_num=2)
        self.assertEqual(first + second, ['A1', 'A3', 'A6'])

    # ── what must stay hidden ────────────────────────────────────────────────────────────────────
    def test_an_artist_customers_cannot_see_is_not_found_by_type(self):
        hidden = self.artist('Hidden', 5.0, [(self.bridal, 1000, 'HD Makeup')], approved=False)
        self.assertNotIn('Hidden', self.search(sub_category_id=self.hd.sub_category_id))
        ArtistProfile.objects.filter(artist_id=hidden.artist_id).update(is_accepting_bookings=False)
        self.assertNotIn('Hidden', self.search(category_id=self.types.category_id))

    def test_a_switched_off_package_or_service_is_not_found_by_type(self):
        PricingPackage.objects.filter(artist_id=self.a2.artist_id).update(is_active=False)
        self.assertEqual(self.search(sub_category_id=self.regular.sub_category_id), [])
        ServiceSubCategory.objects.filter(pk=self.bridal.sub_category_id).update(is_active=False)    # the occasion service is off
        self.assertNotIn('A1', self.search(sub_category_id=self.hd.sub_category_id))

    def test_a_type_that_is_switched_off_is_not_matched_by_text(self):
        ServiceSubCategory.objects.filter(pk=self.hd.sub_category_id).update(is_active=False)
        self.assertEqual(self.search(sub_category_id=self.hd.sub_category_id), [])
        ServiceCategory.objects.filter(pk=self.types.category_id).update(is_active=False)
        self.assertEqual(self.search(sub_category_id=self.regular.sub_category_id), [])

    # ── the customer's service list ──────────────────────────────────────────────────────────────
    def test_a_customer_is_offered_the_types_that_a_visible_artist_has_typed(self):
        self.assertCountEqual(self.services(filter_key='categoryId', filter_value=str(self.types.category_id)),
                              ['Regular Makeup', 'HD Makeup', 'Airbrush Makeup'])            # Matte: nobody typed it
        self.assertEqual(self.services(filter_key='name', filter_value='HD Makeup'), ['HD Makeup'])
        self.assertEqual(self.services(filter_key='name', filter_value='Matte'), [])

    def test_a_type_only_a_hidden_artist_typed_is_not_offered_to_customers(self):
        self.artist('Hidden', 5.0, [(self.bridal, 1000, 'Matte Makeup')], approved=False)
        self.assertNotIn('Matte Makeup', self.services())

    def test_a_type_is_not_offered_when_the_services_it_was_typed_on_are_switched_off(self):
        ServiceSubCategory.objects.filter(pk__in=[self.bridal.sub_category_id, self.brow.sub_category_id]).update(is_active=False)
        self.assertNotIn('HD Makeup', self.services())
        self.assertIn('Regular Makeup', self.services())                                       # still typed on the Party service

    def test_the_other_service_lists_are_as_before(self):
        listed = self.services()
        for name in ('Bridal Makeup', 'Party Makeup', 'Eyebrow Shaping'):
            self.assertIn(name, listed)
        self.assertEqual(listed.count('HD Makeup'), 1)                                       # offered once, never twice
        artist_client, _, _ = make_artist(phone_number='+919000009998', name='Viewer')
        self.assertIn('Matte Makeup', self.services(client=artist_client))                    # an artist sees every live service

    def test_nothing_is_created_or_changed_by_searching(self):
        before = (ServiceSubCategory.objects.count(), PricingPackage.objects.count(), User.objects.count())
        self.search(sub_category_id=self.hd.sub_category_id)
        self.services()
        self.assertEqual((ServiceSubCategory.objects.count(), PricingPackage.objects.count(), User.objects.count()), before)

    # ── by name (category_name / sub_category_name) ──────────────────────────────────────────────
    def test_a_service_name_finds_the_same_artists_as_its_id(self):
        for sub in (self.hd, self.regular, self.airbrush, self.bridal, self.brow, self.matte):
            self.assertEqual(self.search(sub_category_name=sub.name), self.search(sub_category_id=sub.sub_category_id), sub.name)
        self.assertCountEqual(self.search(sub_category_name='HD Makeup'), ['A1', 'A3', 'A6'])

    def test_a_category_name_finds_the_same_artists_as_its_id(self):
        for category in (self.makeup, self.types, self.extra):
            self.assertEqual(self.search(category_name=category.name), self.search(category_id=category.category_id), category.name)
        self.assertCountEqual(self.search(category_name='Makeup Type'), ['A1', 'A2', 'A3', 'A6'])

    def test_a_name_ignores_capital_letters_and_surrounding_spaces(self):
        self.assertCountEqual(self.search(sub_category_name='  hd MAKEUP '), ['A1', 'A3', 'A6'])
        self.assertCountEqual(self.search(category_name=' makeup type'), ['A1', 'A2', 'A3', 'A6'])

    def test_a_name_must_be_the_whole_name_so_makeup_is_not_makeup_type(self):
        self.assertCountEqual(self.search(category_name='Makeup'), ['A1', 'A2', 'A3', 'A4', 'A5'])      # not the Makeup Type artists only
        self.assertEqual(self.search(sub_category_name='HD'), [])
        self.assertEqual(self.search(category_name='Makeup Typ'), [])

    def test_category_name_plus_service_name_needs_one_package_that_is_both(self):
        self.assertCountEqual(self.search(category_name='Makeup', sub_category_name='HD Makeup'), ['A1', 'A3'])
        self.assertCountEqual(self.search(category_name='Makeup Type', sub_category_name='HD Makeup'), ['A1', 'A3', 'A6'])
        self.assertCountEqual(self.search(category_name='Makeup', sub_category_name='Airbrush Makeup'), ['A3'])
        self.assertEqual(self.search(category_name='Additional Services', sub_category_name='Bridal Makeup'), [])

    def test_names_and_ids_can_be_mixed_and_an_id_wins_over_a_name_for_the_same_filter(self):
        self.assertCountEqual(self.search(category_id=self.makeup.category_id, sub_category_name='HD Makeup'), ['A1', 'A3'])
        self.assertCountEqual(self.search(category_name='Makeup', sub_category_id=self.hd.sub_category_id), ['A1', 'A3'])
        self.assertCountEqual(
            self.search(sub_category_id=self.regular.sub_category_id, sub_category_name='HD Makeup'), ['A2'])

    def test_a_name_nothing_matches_finds_nobody_and_does_not_fail(self):
        self.assertEqual(self.search(sub_category_name='Zebra Makeup'), [])
        self.assertEqual(self.search(category_name='Nothing Here'), [])
        self.assertEqual(self.search(category_name='Makeup', sub_category_name='Zebra Makeup'), [])

    def test_a_blank_name_is_ignored_like_no_filter(self):
        everyone = self.search()
        self.assertCountEqual(self.search(sub_category_name='', category_name=''), everyone)
        self.assertCountEqual(self.search(sub_category_name='', category_id=self.makeup.category_id),
                              self.search(category_id=self.makeup.category_id))

    def test_a_switched_off_service_or_category_is_not_found_by_name(self):
        ServiceSubCategory.objects.filter(pk=self.hd.sub_category_id).update(is_active=False)
        self.assertEqual(self.search(sub_category_name='HD Makeup'), [])
        ServiceCategory.objects.filter(pk=self.extra.category_id).update(is_active=False)
        self.assertEqual(self.search(category_name='Additional Services'), [])
        self.assertEqual(self.search(sub_category_name='Eyebrow Shaping'), [])

    def test_a_service_name_used_in_two_categories_finds_both(self):
        same_name = make_sub_category(self.makeup, 'HD Makeup')                              # a real service, not a typed one
        self.artist('A7', 4.2, [(same_name, 3300, None)])
        self.assertCountEqual(self.search(sub_category_name='HD Makeup'), ['A1', 'A3', 'A6', 'A7'])
        self.assertCountEqual(self.search(category_name='Makeup Type', sub_category_name='HD Makeup'), ['A1', 'A3', 'A6'])

    def test_names_work_with_sorting_and_paging(self):
        self.assertEqual(self.search(sub_category_name='HD Makeup', sort_by='rating', sort_order='desc'), ['A1', 'A3', 'A6'])
        first = self.search(category_name='Makeup Type', sort_by='rating', limit=2, page_num=1)
        second = self.search(category_name='Makeup Type', sort_by='rating', limit=2, page_num=2)
        self.assertEqual(first + second, ['A2', 'A1', 'A3', 'A6'])

    def test_the_get_all_names_lead_to_the_same_search(self):
        # The customer app's way in: look the ids up by name in get_all, then search by those ids; names give the same answer.
        listed = self.client.get(SERVICES, {'filter_key': 'name', 'filter_value': 'HD Makeup'}).data['data']['data']
        by_id = self.search(sub_category_id=listed[0]['subCategoryId'])
        self.assertEqual(by_id, self.search(sub_category_name=listed[0]['name']))
