"""City search follows the cities an artist serves (their active Service Areas), not the city they registered in. Whole-city match,
case ignored, the same rule Home Visit booking uses; an artist with no service area is not shown for a city search; search without a
city, and every other filter, behave as before."""
from django.test import TestCase

from sunndari_apps.artists.models import ArtistProfile, ArtistServiceArea
from tests.test_customers import make_artist, make_category, make_customer, make_package, make_sub_category

URL = '/customers/artists/search/'


class SearchFixture(TestCase):

    def setUp(self):
        self.client_, _ = make_customer(phone_number='+919800000001')
        self.count = 0

    def artist(self, registered, areas=(), price=1500, inactive=(), sub_category=None, rating=None):
        self.count += 1
        _, _, profile = make_artist(phone_number=f'+9198000001{self.count:02d}')
        ArtistProfile.objects.filter(pk=profile.pk).update(city=registered, **({'avg_rating': rating} if rating is not None else {}))
        make_package(profile, sub_category=sub_category, price=price)
        for city in areas:
            ArtistServiceArea.objects.create(artist=profile, city=city)
        for city in inactive:
            ArtistServiceArea.objects.create(artist=profile, city=city, is_active=False)
        return profile

    def ids(self, **query):
        resp = self.client_.get(URL, {'limit': 50, **query})
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['artistId'] for row in resp.data['data']['data']]


class CityFollowsServiceAreasTest(SearchFixture):

    def test_the_audit_table(self):
        a = self.artist('Ahmedabad', ['Ahmedabad', 'Vadodara'])
        b = self.artist('Ahmedabad', ['Ahmedabad', 'Gandhinagar'])
        c = self.artist('Vadodara', ['Vadodara', 'Surat'])
        d = self.artist('Surat', ['Ahmedabad', 'Vadodara'])
        e = self.artist('Ahmedabad', ['Ahmedabad'])
        f = self.artist('Ahmedabad', ['Gandhinagar'])
        self.assertEqual(set(self.ids(city='Vadodara')), {a.artist_id, c.artist_id, d.artist_id})
        self.assertEqual(set(self.ids(city='Ahmedabad')), {a.artist_id, b.artist_id, d.artist_id, e.artist_id})
        self.assertNotIn(f.artist_id, self.ids(city='Ahmedabad'))
        self.assertNotIn(b.artist_id, self.ids(city='Vadodara'))

    def test_the_registered_city_alone_no_longer_makes_an_artist_show(self):
        artist = self.artist('Vadodara', ['Surat'])
        self.assertEqual(self.ids(city='Vadodara'), [])
        self.assertEqual(self.ids(city='Surat'), [artist.artist_id])

    def test_an_artist_with_no_service_area_is_not_shown_for_a_city_search_but_is_without_one(self):
        artist = self.artist('Vadodara', [])
        self.assertEqual(self.ids(city='Vadodara'), [])
        self.assertIn(artist.artist_id, self.ids())

    def test_an_inactive_service_area_does_not_count(self):
        artist = self.artist('Ahmedabad', ['Ahmedabad'], inactive=['Vadodara'])
        self.assertEqual(self.ids(city='Vadodara'), [])
        ArtistServiceArea.objects.filter(artist=artist, city='Vadodara').update(is_active=True)
        self.assertEqual(self.ids(city='Vadodara'), [artist.artist_id])

    def test_the_latest_saved_areas_are_used(self):
        artist = self.artist('Ahmedabad', ['Ahmedabad'])
        self.assertEqual(self.ids(city='Surat'), [])
        ArtistServiceArea.objects.create(artist=artist, city='Surat')
        self.assertEqual(self.ids(city='Surat'), [artist.artist_id])
        ArtistServiceArea.objects.filter(artist=artist, city='Surat').delete()
        self.assertEqual(self.ids(city='Surat'), [])


class CityMatchingIsWholeAndCaseBlindTest(SearchFixture):

    def test_case_and_surrounding_spaces_do_not_matter(self):
        artist = self.artist('Ahmedabad', ['Vadodara'])
        for typed in ('vadodara', 'VADODARA', '  Vadodara  ', 'vAdOdArA'):
            self.assertEqual(self.ids(city=typed), [artist.artist_id], repr(typed))

    def test_a_part_of_a_city_name_is_not_a_match(self):
        self.artist('Ahmedabad', ['Jaipur', 'Kanpur', 'Vadodara'])
        for part in ('pur', 'Vado', 'dara', 'Jai', 'Kan', 'Jaipur Rural'):
            self.assertEqual(self.ids(city=part), [], part)

    def test_similar_cities_are_never_treated_as_the_same(self):
        artist = self.artist('Ahmedabad', ['Surat'])
        for other in ('Suratgarh', 'Sūrat', 'Surat City', 'Barat'):
            self.assertEqual(self.ids(city=other), [], other)
        self.assertEqual(self.ids(city='Surat'), [artist.artist_id])

    def test_hostile_and_empty_city_values_find_nobody_and_never_break(self):
        self.artist('Ahmedabad', ['Ahmedabad'])
        for junk in ("' OR 1=1 --", '%', '_', 'x' * 100, '<script>', 'Ahmedabad%'):
            self.assertEqual(self.ids(city=junk), [], junk)

    def test_a_city_left_out_is_no_filter_and_a_blank_one_is_refused_as_before(self):
        artist = self.artist('Ahmedabad', ['Ahmedabad'])
        self.assertIn(artist.artist_id, self.ids())
        for blank in ('', '   '):
            self.assertEqual(self.client_.get(URL, {'city': blank}).status_code, 400, repr(blank))        # unchanged: the field may not be blank

    def test_an_invalid_city_is_simply_no_results(self):
        self.artist('Ahmedabad', ['Ahmedabad'])
        self.assertEqual(self.ids(city='Atlantis'), [])


class NoDuplicatesAndOtherFiltersTest(SearchFixture):

    def test_an_artist_serving_many_cities_appears_once(self):
        artist = self.artist('Ahmedabad', ['Vadodara', 'Surat', 'Rajkot', 'Anand'])
        self.assertEqual(self.ids(city='Vadodara'), [artist.artist_id])
        resp = self.client_.get(URL, {'city': 'Vadodara'})
        self.assertEqual(len(resp.data['data']['data']), 1)

    def test_a_city_written_two_ways_for_one_artist_is_still_one_row(self):
        artist = self.artist('Ahmedabad', ['Vadodara'])
        ArtistServiceArea.objects.filter(artist=artist).update(city='vadodara')
        self.assertEqual(self.ids(city='VADODARA'), [artist.artist_id])

    def test_the_starting_price_is_not_changed_by_the_city_filter(self):
        artist = self.artist('Ahmedabad', ['Vadodara', 'Surat'], price=1800)
        make_package(artist, price=900, name='Cheaper')
        without = self.client_.get(URL, {'limit': 50}).data['data']['data']
        with_city = self.client_.get(URL, {'city': 'Vadodara', 'limit': 50}).data['data']['data']
        self.assertEqual([r['startingPrice'] for r in with_city], [r['startingPrice'] for r in without if r['artistId'] == artist.artist_id])

    def test_it_works_with_price_rating_and_service_filters(self):
        cheap = self.artist('Ahmedabad', ['Vadodara'], price=1000, rating=4.8)
        dear = self.artist('Ahmedabad', ['Vadodara'], price=9000, rating=3.0)
        elsewhere = self.artist('Ahmedabad', ['Surat'], price=1000, rating=4.9)
        self.assertEqual(set(self.ids(city='Vadodara')), {cheap.artist_id, dear.artist_id})
        self.assertEqual(self.ids(city='Vadodara', max_price=2000), [cheap.artist_id])
        self.assertEqual(self.ids(city='Vadodara', min_price=5000), [dear.artist_id])
        self.assertEqual(self.ids(city='Vadodara', min_rating=4), [cheap.artist_id])
        self.assertNotIn(elsewhere.artist_id, self.ids(city='Vadodara', min_rating=4))

    def test_it_works_with_a_category_filter(self):
        sub_a, sub_b = make_sub_category(make_category('Cat A'), 'Service A'), make_sub_category(make_category('Cat B'), 'Service B')
        a = self.artist('Ahmedabad', ['Vadodara'], sub_category=sub_a)
        b = self.artist('Ahmedabad', ['Vadodara'], sub_category=sub_b)
        self.assertEqual(self.ids(city='Vadodara', sub_category_id=sub_a.sub_category_id), [a.artist_id])
        self.assertEqual(self.ids(city='Vadodara', sub_category_id=sub_b.sub_category_id), [b.artist_id])

    def test_sorting_and_pagination_keep_working_with_a_city(self):
        made = [self.artist('Ahmedabad', ['Vadodara'], rating=3 + i * 0.5) for i in range(5)]
        elsewhere = self.artist('Ahmedabad', ['Surat'], rating=5)
        first = self.client_.get(URL, {'city': 'Vadodara', 'limit': 2, 'page_num': 1, 'sort_by': 'rating', 'sort_order': 'desc'})
        second = self.client_.get(URL, {'city': 'Vadodara', 'limit': 2, 'page_num': 2, 'sort_by': 'rating', 'sort_order': 'desc'})
        got = [r['artistId'] for r in first.data['data']['data']] + [r['artistId'] for r in second.data['data']['data']]
        self.assertEqual(got, [m.artist_id for m in reversed(made)][:4])
        self.assertNotIn(elsewhere.artist_id, got)
        self.assertEqual(first.data['data']['totalPage'], 3)

    def test_without_a_city_every_visible_artist_still_shows(self):
        a = self.artist('Ahmedabad', ['Surat'])
        b = self.artist('Vadodara', [])
        self.assertEqual(set(self.ids()), {a.artist_id, b.artist_id})

    def test_a_hidden_artist_stays_hidden_whatever_their_areas(self):
        artist = self.artist('Ahmedabad', ['Vadodara'])
        ArtistProfile.objects.filter(pk=artist.pk).update(is_accepting_bookings=False)
        self.assertEqual(self.ids(city='Vadodara'), [])

    def test_the_number_of_queries_does_not_grow_with_the_artists(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for _ in range(2):
            self.artist('Ahmedabad', ['Vadodara', 'Surat'])
        with CaptureQueriesContext(connection) as small:
            self.client_.get(URL, {'city': 'Vadodara', 'limit': 50})
        for _ in range(6):
            self.artist('Ahmedabad', ['Vadodara', 'Surat'])
        with CaptureQueriesContext(connection) as large:
            self.client_.get(URL, {'city': 'Vadodara', 'limit': 50})
        self.assertEqual(len(small), len(large))
