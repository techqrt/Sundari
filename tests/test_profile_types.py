"""R15: an artist can be Freelance, In-Studio, or both. `profile_types` holds everything they work as; the single
`profile_type` older apps read and send stays, always equal to the first of them, so nothing an older app does can drop the
other type by accident."""
import importlib

from django.apps import apps as django_apps
from django.test import TestCase
from rest_framework.test import APIClient

from sunndari_apps.artists.models import ArtistProfile
from tests.test_admin_panel import make_admin_client
from tests.test_customers import make_artist, make_customer, make_location_type, make_location_preference, make_package, make_sub_category

UPDATE = '/artists/profile/update/'


class ProfileTypesTest(TestCase):

    def setUp(self):
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800100001')
        self.customer_client, _ = make_customer(phone_number='+919800100002')
        make_package(self.profile, sub_category=make_sub_category(), price=1500, duration=60)
        make_location_preference(self.profile, make_location_type('Home Visit'))

    def put(self, **body):
        return self.artist_client.put(UPDATE, body, format='json')

    def fresh(self):
        return ArtistProfile.objects.get(artist_id=self.profile.artist_id)

    def own(self):
        response = self.artist_client.get('/artists/profile/get/')
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    def stored(self):
        profile = self.fresh()
        return profile.profile_type, [t for t in profile.profile_types.split(',') if t]

    # -- saving ------------------------------------------------------------------------------------------------
    def test_both_types_can_be_saved_and_read_back(self):
        response = self.put(profile_types=['freelance', 'studio'])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(), ('freelance', ['freelance', 'studio']))
        data = self.own()
        self.assertEqual(data['profileTypes'], ['freelance', 'studio'])
        self.assertEqual(data['profileType'], 'freelance')

    def test_the_order_chosen_is_kept_and_the_first_is_the_single_value(self):
        self.put(profile_types=['studio', 'freelance'])
        self.assertEqual(self.stored(), ('studio', ['studio', 'freelance']))
        self.assertEqual(self.own()['profileType'], 'studio')

    def test_one_type_still_works_as_a_list_and_can_be_narrowed_again(self):
        self.put(profile_types=['studio'])
        self.assertEqual(self.stored(), ('studio', ['studio']))
        self.put(profile_types=['freelance', 'studio'])
        self.put(profile_types=['freelance'])
        self.assertEqual(self.stored(), ('freelance', ['freelance']))

    def test_invalid_lists_are_refused_and_change_nothing(self):
        self.put(profile_types=['freelance', 'studio'])
        for value in ([], ['agency'], ['freelance', 'freelance'], ['freelance', 'studio', 'studio'],
                      ['freelance', 'studio', 'freelance'], 'freelance', None, [None], [1], {'a': 1}, ['Freelance'], ['studio ']):
            response = self.put(profile_types=value)
            self.assertEqual(response.status_code, 400, value)
        self.assertEqual(self.stored(), ('freelance', ['freelance', 'studio']))

    def test_if_both_fields_are_sent_the_list_wins(self):
        self.put(profile_type='studio', profile_types=['freelance', 'studio'])
        self.assertEqual(self.stored(), ('freelance', ['freelance', 'studio']))

    def test_other_profile_edits_keep_both_types(self):
        self.put(profile_types=['freelance', 'studio'])
        for body in ({'bio': 'Hello'}, {'city': 'Lucknow'}, {'display_name': 'Glam'}, {'experience_range': '1-3'}):
            self.assertEqual(self.put(**body).status_code, 200, body)
        self.assertEqual(self.stored(), ('freelance', ['freelance', 'studio']))

    # -- older app versions -------------------------------------------------------------------------------------
    def test_an_older_app_sending_one_value_sets_exactly_that_type(self):
        response = self.put(profile_type='studio')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.stored(), ('studio', ['studio']))
        data = self.own()
        self.assertEqual((data['profileType'], data['profileTypes']), ('studio', ['studio']))

    def test_an_older_app_resending_the_first_value_cannot_drop_the_second_type(self):
        self.put(profile_types=['freelance', 'studio'])
        self.put(profile_type='freelance')
        self.assertEqual(self.stored(), ('freelance', ['freelance', 'studio']))

    def test_an_older_app_sending_the_other_type_makes_it_first_and_keeps_both(self):
        self.put(profile_types=['freelance', 'studio'])
        self.put(profile_type='studio')
        self.assertEqual(self.stored(), ('studio', ['studio', 'freelance']))

    def test_an_older_app_sending_a_type_outside_the_list_replaces_it(self):
        self.put(profile_types=['studio'])
        self.put(profile_type='freelance')
        self.assertEqual(self.stored(), ('freelance', ['freelance']))

    def test_an_older_app_reading_the_profile_still_gets_one_valid_value(self):
        self.put(profile_types=['studio', 'freelance'])
        self.assertIn(self.own()['profileType'], ('freelance', 'studio'))

    def test_the_single_value_is_still_validated(self):
        for value in ('agency', '', None, 'Freelance', ['freelance']):
            self.assertEqual(self.put(profile_type=value).status_code, 400, value)

    # -- existing artists --------------------------------------------------------------------------------------
    def test_the_migration_gives_every_existing_single_type_artist_the_same_type_as_a_list(self):
        migration = importlib.import_module('sunndari_apps.artists.migrations.0025_artist_profile_types')
        ArtistProfile.objects.filter(pk=self.profile.pk).update(profile_type='studio', profile_types='')
        _, _, other = make_artist(phone_number='+919800100009')
        ArtistProfile.objects.filter(pk=other.pk).update(profile_type=None, profile_types='')
        _, _, third = make_artist(phone_number='+919800100010')
        ArtistProfile.objects.filter(pk=third.pk).update(profile_type='freelance', profile_types='freelance,studio')
        migration.backfill_profile_types(django_apps, None)
        self.assertEqual(self.stored(), ('studio', ['studio']))
        self.assertEqual(ArtistProfile.objects.get(pk=other.pk).profile_types, '')            # nothing chosen stays nothing
        self.assertEqual(ArtistProfile.objects.get(pk=third.pk).profile_types, 'freelance,studio')    # never overwritten

    def test_an_artist_with_only_the_old_value_reads_as_a_one_item_list_after_the_migration(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(profile_type='freelance', profile_types='freelance')
        data = self.own()
        self.assertEqual((data['profileType'], data['profileTypes']), ('freelance', ['freelance']))

    def test_an_artist_who_never_chose_has_an_empty_list(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(profile_type=None, profile_types='')
        data = self.own()
        self.assertEqual(data['profileTypes'], [])
        self.assertIsNone(data.get('profileType'))

    # -- onboarding ----------------------------------------------------------------------------------------------
    def test_choosing_types_completes_the_registration_details_step(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(profile_type=None, profile_types='')
        self.put(display_name='Glam', date_of_birth='1995-01-01')
        before = self.artist_client.get('/artists/onboarding/status/').json()['data']['steps']['registrationFields']
        self.assertFalse(before)
        self.put(profile_types=['freelance', 'studio'])
        after = self.artist_client.get('/artists/onboarding/status/').json()['data']['steps']['registrationFields']
        self.assertTrue(after)

    # -- where it is shown --------------------------------------------------------------------------------------
    def test_customers_see_both_on_the_artist_page_and_on_a_public_profile_call(self):
        self.put(profile_types=['studio', 'freelance'])
        page = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id}).json()['data']['profile']
        self.assertEqual((page['profileType'], page['profileTypes']), ('studio', ['studio', 'freelance']))
        other = self.customer_client.get('/artists/profile/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(other.status_code, 200, other.content)
        self.assertEqual(other.json()['data']['profileTypes'], ['studio', 'freelance'])

    def test_the_public_share_page_shows_both(self):
        self.put(profile_types=['freelance', 'studio'])
        slug = self.artist_client.get('/artists/profile/share_link/').json()['data']['slug']
        response = APIClient().get('/public/artists/get/', {'slug': slug})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()['data']
        self.assertEqual((data['profileType'], data['profileTypes']), ('freelance', ['freelance', 'studio']))

    def test_the_admin_review_detail_shows_both(self):
        admin, _ = make_admin_client()
        self.put(profile_types=['freelance', 'studio'])
        response = admin.get('/admin-panel/artists/review/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['data']['profileTypes'], ['freelance', 'studio'])

    # -- who may change it ---------------------------------------------------------------------------------------
    def test_other_roles_cannot_set_it(self):
        self.assertEqual(self.customer_client.put(UPDATE, {'profile_types': ['studio']}, format='json').status_code, 400)
        self.assertEqual(APIClient().put(UPDATE, {'profile_types': ['studio']}, format='json').status_code, 401)

    def test_a_hidden_artist_exposes_no_types(self):
        self.put(profile_types=['freelance', 'studio'])
        ArtistProfile.objects.filter(pk=self.profile.pk).update(is_accepting_bookings=False)
        response = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('studio', response.content.decode())
