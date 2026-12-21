"""Task 3 of the location fix: "my city" searches the customer's own city, supplied by the backend, never typed by the model. Driven the way
Gemini drives the tool (through the real runner, validation and the customer app's own search view)."""
from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, ArtistServiceArea
from sunndari_apps.chatbot.customer_location import SOURCE_APP, SOURCE_DEFAULT_ADDRESS, CustomerLocation
from sunndari_apps.chatbot.tools import ToolContext, ToolRunner
from tests.test_chatbot_tools import ToolsBase


class MyCityBase(ToolsBase):

    def setUp(self):
        super().setUp()
        ArtistServiceArea.objects.create(artist=self.profile, city='Surat')        # registered in Ahmedabad, also serves Surat
        self.here = lambda city, source=SOURCE_APP: CustomerLocation(city, source)

    def my_city(self, city, **args):
        return self.lookup('search_artists', {'use_my_city': True, **args}, location=self.here(city))

    def ids(self, data):
        return sorted(a['artistId'] for a in data['artists'])


class MyCitySearchTest(MyCityBase):

    def test_my_city_searches_the_customers_city(self):
        data, error = self.my_city('Surat')
        self.assertFalse(error)
        self.assertEqual(data['searchedCity'], 'Surat')
        self.assertEqual(self.ids(data), [self.profile.pk])

    def test_each_city_gets_its_own_artists(self):
        for city, expected in (('Ahmedabad', [self.profile.pk]), ('Pune', [self.other.pk]), ('Surat', [self.profile.pk])):
            data, _ = self.my_city(city)
            self.assertEqual(self.ids(data), expected, city)

    def test_an_artist_registered_elsewhere_but_serving_the_city_is_found(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(city='Ahmedabad')
        data, _ = self.my_city('Surat')
        self.assertIn(self.profile.pk, self.ids(data))

    def test_an_artist_registered_in_the_city_but_not_serving_it_is_not_found(self):
        ArtistProfile.objects.filter(pk=self.other.pk).update(city='Surat')        # registered in Surat, serves only Pune
        data, _ = self.my_city('Surat')
        self.assertNotIn(self.other.pk, self.ids(data))

    def test_a_named_city_wins_over_my_city(self):
        data, _ = self.lookup('search_artists', {'use_my_city': True, 'city': 'Pune'}, location=self.here('Surat'))
        self.assertEqual(data['searchedCity'], 'Pune')
        self.assertEqual(self.ids(data), [self.other.pk])

    def test_the_budget_applies_with_my_city(self):
        found, _ = self.my_city('Surat', max_price=2500)
        self.assertEqual(self.ids(found), [self.profile.pk])
        none, _ = self.my_city('Surat', max_price=1500)
        self.assertEqual(none['artists'], [])

    def test_the_default_address_city_works_the_same(self):
        data, _ = self.lookup('search_artists', {'use_my_city': True}, location=self.here('Surat', SOURCE_DEFAULT_ADDRESS))
        self.assertEqual(self.ids(data), [self.profile.pk])

    def test_my_city_is_remembered_as_my_city_not_as_the_city_it_was(self):
        runner = ToolRunner('customer', ToolContext(user_id=self.customer.user_id, role='customer', location=self.here('Surat')))
        runner('search_artists', {'use_my_city': True, 'max_price': 5000})
        _, _, state = runner.collected()
        self.assertEqual(state['lastSearch'], {'useMyCity': True, 'maxPrice': 5000.0})

    def test_without_the_flag_and_without_a_city_nothing_filters_by_city(self):
        data, _ = self.lookup('search_artists', {}, location=self.here('Surat'))
        self.assertNotIn('searchedCity', data)
        self.assertEqual(self.ids(data), sorted([self.profile.pk, self.other.pk]))

    def test_the_flag_must_be_true_or_false(self):
        for bad in ('yes', 1, 'true', [True]):
            data, error = self.lookup('search_artists', {'use_my_city': bad}, location=self.here('Surat'))
            self.assertTrue(error, bad)
            self.assertIn('true or false', data['error'])


class UnknownCityTest(MyCityBase):

    def test_my_city_with_no_known_city_does_not_search_and_asks(self):
        data, error = self.lookup('search_artists', {'use_my_city': True, 'max_price': 5000})
        self.assertTrue(error)
        self.assertIn(Constants.chatbot_location_needed, data['error'])
        self.assertIn('do not search', data['error'])
        self.assertNotIn('Ahmedabad', data['error'])

    def test_no_city_is_ever_guessed_when_it_is_unknown(self):
        runner = ToolRunner('customer', ToolContext(user_id=self.customer.user_id, role='customer'))
        runner('search_artists', {'use_my_city': True})
        cards, _, state = runner.collected()
        self.assertEqual((cards, state), ([], {}))

    def test_a_named_city_still_works_when_the_customers_city_is_unknown(self):
        data, error = self.lookup('search_artists', {'use_my_city': True, 'city': 'Pune'})
        self.assertFalse(error)
        self.assertEqual(self.ids(data), [self.other.pk])


class NothingFoundTest(MyCityBase):

    def test_an_empty_result_names_the_city_and_offers_budget_before_another_city(self):
        data, error = self.my_city('Pune', max_price=100)
        self.assertFalse(error)
        note = data['note']
        self.assertEqual(data['artists'], [])
        self.assertIn('in Pune', note)
        self.assertLess(note.index('loosen the budget'), note.index('different city'))
        self.assertIn('never search another city on your own', note)
        self.assertNotIn('no artists there yet', note)                 # Pune is served; the budget is the problem

    def test_a_city_no_artist_serves_is_said_plainly(self):
        data, _ = self.my_city('Jaipur')
        self.assertEqual(data['artists'], [])
        self.assertIn('No artist has Jaipur as a service area yet', data['note'])
        self.assertIn('Sundari has no artists there yet', data['note'])

    def test_an_inactive_service_area_does_not_count_as_served(self):
        ArtistServiceArea.objects.create(artist=self.other, city='Jaipur', is_active=False)
        data, _ = self.my_city('Jaipur')
        self.assertIn('no artists there yet', data['note'])

    def test_a_search_without_a_city_keeps_the_old_note(self):
        data, _ = self.lookup('search_artists', {'max_price': 100})
        self.assertIn('loosen one', data['note'])
        self.assertNotIn('searchedCity', data)


class EndToEndTest(MyCityBase):
    """Through the real endpoint: the app's city, the fake model asking for "my city", and the real search behind it."""

    def test_surat_customer_gets_surat_artists_and_budget_applies(self):
        data, fake = self.ask([('search_artists', {'use_my_city': True, 'max_price': 5000})],
                              'Bridal makeup artists in my city under 5000', current_city='Surat')
        items = data['message']['cards'][0]['items']
        self.assertEqual([i['artistId'] for i in items], [self.profile.pk])
        self.assertEqual(fake.tool_results[0][0]['searchedCity'], 'Surat')

    def test_the_same_question_follows_the_customer_to_another_city(self):
        results = []
        for city in ('Surat', 'Pune', 'Ahmedabad'):
            _, fake = self.ask([('search_artists', {'use_my_city': True})], 'artists in my city', current_city=city)
            results.append(fake.tool_results[0][0]['searchedCity'])
        self.assertEqual(results, ['Surat', 'Pune', 'Ahmedabad'])

    def test_with_no_location_the_answer_is_the_ask_and_no_artists_are_shown(self):
        data, fake = self.ask([('search_artists', {'use_my_city': True})], 'artists near me')
        body, error = fake.tool_results[0]
        self.assertTrue(error)
        self.assertIn(Constants.chatbot_location_needed, body['error'])
        self.assertEqual(data['message']['cards'], [])

    def test_the_default_saved_address_is_used_when_the_app_sends_no_city(self):
        from tests.test_chatbot_customer_location import address
        address(self.customer, 'Pune', default=True)
        _, fake = self.ask([('search_artists', {'use_my_city': True})], 'artists in my city')
        self.assertEqual(fake.tool_results[0][0]['searchedCity'], 'Pune')

    def test_the_customers_move_is_followed_on_the_next_message(self):
        first, _ = self.ask([('search_artists', {'use_my_city': True})], 'artists in my city', current_city='Pune')
        conversation = first['conversationId']
        _, fake = self.ask([('search_artists', {'use_my_city': True})], 'and again', current_city='Surat', conversation_id=conversation)
        self.assertEqual(fake.tool_results[0][0]['searchedCity'], 'Surat')


class RegisteredCityTest(MyCityBase):
    """The model is shown an artist's profile city as registeredCity, with a note that every listed artist serves the searched city, so an artist
    registered in Ahmedabad who serves Surat is never described as being somewhere the customer is not. The app's card keeps city."""

    def test_the_model_gets_registered_city_and_never_a_plain_city_per_artist(self):
        data, _ = self.my_city('Surat')
        artist = data['artists'][0]
        self.assertEqual(artist['registeredCity'], 'Ahmedabad')                  # registered in Ahmedabad, serves Surat
        self.assertNotIn('city', artist)

    def test_a_found_search_says_every_listed_artist_serves_the_searched_city(self):
        data, _ = self.my_city('Surat')
        self.assertIn('Every artist listed serves Surat', data['note'])
        self.assertIn('registeredCity is only where they signed up', data['note'])
        named, _ = self.lookup('search_artists', {'city': 'Pune'})
        self.assertIn('Every artist listed serves Pune', named['note'])

    def test_a_search_without_a_city_has_no_serves_note(self):
        data, _ = self.lookup('search_artists', {})
        self.assertNotIn('note', data)

    def test_an_empty_search_keeps_its_own_note(self):
        data, _ = self.my_city('Surat', max_price=1)
        self.assertNotIn('Every artist listed serves', data['note'])
        self.assertIn('in Surat', data['note'])

    def test_the_apps_card_still_carries_city_for_each_artist(self):
        runner = ToolRunner('customer', ToolContext(user_id=self.customer.user_id, role='customer', location=self.here('Surat')))
        runner('search_artists', {'use_my_city': True})
        cards, _, _ = runner.collected()
        item = cards[0]['items'][0]
        self.assertEqual(item['city'], 'Ahmedabad')
        self.assertNotIn('registeredCity', item)
