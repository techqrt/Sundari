"""R9: an artist's experience is a fixed range (0-1, 1-3, 3-5, 5-10, 10+) shown exactly as chosen, never averaged. The old
whole number stays, as the low end of the range, so sorting and older app versions keep working; artists who never picked a
range keep showing their number."""
from django.test import TestCase
from rest_framework.test import APIClient

from sunndari_apps.artists.models import ArtistProfile
from tests.test_admin_panel import make_admin_client
from tests.test_customers import make_artist, make_customer, make_location_type, make_location_preference, make_package, make_sub_category

UPDATE = '/artists/profile/update/'
RANGES = {'0-1': 0, '1-3': 1, '3-5': 3, '5-10': 5, '10+': 10}


class ExperienceRangeTest(TestCase):

    def setUp(self):
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800090001')
        self.customer_client, _ = make_customer(phone_number='+919800090002')
        make_package(self.profile, sub_category=make_sub_category(), price=1500, duration=60)
        make_location_preference(self.profile, make_location_type('Home Visit'))

    def put(self, **body):
        return self.artist_client.put(UPDATE, body, format='json')

    def fresh(self):
        return ArtistProfile.objects.get(artist_id=self.profile.artist_id)

    def own_profile(self):
        response = self.artist_client.get('/artists/profile/get/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    # -- saving ------------------------------------------------------------------------------------------------
    def test_every_range_is_saved_exactly_with_its_low_end_as_the_number(self):
        for choice, low in RANGES.items():
            response = self.put(experience_range=choice)
            self.assertEqual(response.status_code, 200, (choice, response.content))
            profile = self.fresh()
            self.assertEqual((profile.experience_range, profile.years_experience), (choice, low), choice)

    def test_the_own_profile_returns_the_range_unchanged(self):
        for choice in RANGES:
            self.put(experience_range=choice)
            data = self.own_profile()
            self.assertEqual(data['experienceRange'], choice)
            self.assertEqual(data['yearsExperience'], RANGES[choice])

    def test_invalid_ranges_are_refused_and_change_nothing(self):
        self.put(experience_range='1-3')
        for value in ('2', '1-2', '0-3', '10', '10+ ', 'abc', '', 5, None, ['1-3'], {'a': 1}, '1–3', '3-1'):
            response = self.put(experience_range=value)
            self.assertEqual(response.status_code, 400, value)
        profile = self.fresh()
        self.assertEqual((profile.experience_range, profile.years_experience), ('1-3', 1))

    def test_a_plain_number_from_an_older_app_still_works_and_clears_the_range(self):
        self.put(experience_range='5-10')
        response = self.put(years_experience=7)
        self.assertEqual(response.status_code, 200, response.content)
        profile = self.fresh()
        self.assertEqual(profile.years_experience, 7)
        self.assertIsNone(profile.experience_range)               # the range would no longer be true
        data = self.own_profile()
        self.assertEqual((data['yearsExperience'], data['experienceRange']), (7, None))

    def test_if_both_are_sent_the_range_wins(self):
        response = self.put(experience_range='3-5', years_experience=9)
        self.assertEqual(response.status_code, 200)
        profile = self.fresh()
        self.assertEqual((profile.experience_range, profile.years_experience), ('3-5', 3))

    def test_other_profile_updates_do_not_touch_the_range(self):
        self.put(experience_range='1-3')
        self.put(bio='Hello', city='Lucknow')
        profile = self.fresh()
        self.assertEqual((profile.experience_range, profile.years_experience), ('1-3', 1))

    def test_a_range_can_be_changed_to_another(self):
        self.put(experience_range='1-3')
        self.put(experience_range='10+')
        self.assertEqual(self.fresh().experience_range, '10+')

    def test_other_roles_cannot_set_it(self):
        response = self.customer_client.put(UPDATE, {'experience_range': '1-3'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(APIClient().put(UPDATE, {'experience_range': '1-3'}, format='json').status_code, 401)
        self.assertIsNone(self.fresh().experience_range)

    # -- older artists -------------------------------------------------------------------------------------------
    def test_an_artist_who_never_picked_a_range_keeps_their_number_and_a_null_range(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(years_experience=4, experience_range=None)
        data = self.own_profile()
        self.assertEqual((data['yearsExperience'], data['experienceRange']), (4, None))
        page = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id}).json()['data']['profile']
        self.assertEqual((page['yearsExperience'], page['experienceRange']), (4, None))

    # -- where customers and admins see it -----------------------------------------------------------------------
    def test_the_customer_artist_page_shows_the_exact_range(self):
        self.put(experience_range='3-5')
        response = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 200, response.content)
        profile = response.json()['data']['profile']
        self.assertEqual(profile['experienceRange'], '3-5')
        self.assertEqual(profile['yearsExperience'], 3)

    def test_search_results_show_the_range_and_still_sort_by_experience(self):
        second_client, _, second = make_artist(phone_number='+919800090003')
        make_package(second, sub_category=make_sub_category(), price=1500, duration=60, name='Other')
        make_location_preference(second, make_location_type('Home Visit'))
        self.put(experience_range='1-3')
        second_client.put(UPDATE, {'experience_range': '10+'}, format='json')
        response = self.customer_client.get('/customers/artists/search/', {'sort_by': 'experience', 'sort_order': 'desc'})
        self.assertEqual(response.status_code, 200, response.content)
        rows = response.json()['data']['data']
        ours = {row['artistId']: row for row in rows}
        self.assertEqual(ours[self.profile.artist_id]['experienceRange'], '1-3')
        self.assertEqual(ours[second.artist_id]['experienceRange'], '10+')
        order = [row['artistId'] for row in rows]
        self.assertLess(order.index(second.artist_id), order.index(self.profile.artist_id))

    def test_the_public_share_page_shows_the_range(self):
        self.put(experience_range='5-10')
        slug = self.artist_client.get('/artists/profile/share_link/').json()['data']['slug']
        response = APIClient().get('/public/artists/get/', {'slug': slug})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['data']['experienceRange'], '5-10')

    def test_the_admin_review_detail_shows_the_range(self):
        admin, _ = make_admin_client()
        self.put(experience_range='0-1')
        response = admin.get('/admin-panel/artists/review/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['data']['experienceRange'], '0-1')

    def test_the_admin_review_queue_shows_the_range(self):
        from sunndari_apps.core.models.approval_status import ApprovalStatus
        admin, _ = make_admin_client()
        pending, _ = ApprovalStatus.objects.get_or_create(name='pending', defaults={'description': 'Pending'})
        ArtistProfile.objects.filter(pk=self.profile.pk).update(approval_status=pending, submitted_for_review_at='2026-11-01T00:00:00Z')
        self.put(experience_range='1-3')
        response = admin.get('/admin-panel/artists/review_queue/get_all/')
        self.assertEqual(response.status_code, 200, response.content)
        rows = {row['artistId']: row for row in response.json()['data']['data']}
        self.assertEqual(rows[self.profile.artist_id]['experienceRange'], '1-3')

    def test_a_hidden_artist_exposes_no_range(self):
        self.put(experience_range='1-3')
        ArtistProfile.objects.filter(pk=self.profile.pk).update(is_accepting_bookings=False)
        response = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('1-3', response.content.decode())
