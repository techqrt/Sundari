"""Task 4 of the location fix: follow-up questions. The remembered search keeps budget, service and rating; a named city replaces the old
one; "my city" is remembered as "my city" (never as the city it happened to be), so a move is followed and a stale city never comes back."""
from sunndari_apps.chatbot.models import ChatbotConversation
from tests.test_chatbot_search_my_city import MyCityBase


class FollowUpBase(MyCityBase):

    def say(self, script, text, conversation=None, **extra):
        """One message; returns (conversation id, what the model was told, the tool outcomes)."""
        if conversation:
            extra['conversation_id'] = conversation
        data, fake = self.ask(script, text, **extra)
        return data['conversationId'], fake.calls[0]['system'], fake.tool_results

    def remembered(self, conversation):
        return ChatbotConversation.get_state(conversation).get('lastSearch')


class RememberedSearchTest(FollowUpBase):

    def test_a_named_city_is_remembered_by_name(self):
        conversation, _, _ = self.say([('search_artists', {'city': 'Pune', 'max_price': 5000})], 'bridal artists in Pune under 5000')
        self.assertEqual(self.remembered(conversation), {'city': 'Pune', 'maxPrice': 5000.0})

    def test_my_city_is_remembered_as_my_city_without_the_city_it_was(self):
        conversation, _, _ = self.say([('search_artists', {'use_my_city': True, 'max_price': 5000})], 'in my city under 5000', current_city='Surat')
        saved = self.remembered(conversation)
        self.assertEqual(saved, {'useMyCity': True, 'maxPrice': 5000.0})
        self.assertNotIn('city', saved)

    def test_an_empty_search_still_remembers_its_filters(self):
        conversation, _, _ = self.say([('search_artists', {'use_my_city': True, 'max_price': 100})], 'in my city under 100', current_city='Pune')
        self.assertEqual(self.remembered(conversation), {'useMyCity': True, 'maxPrice': 100.0})


class CityChangesTest(FollowUpBase):

    def test_a_move_is_followed_and_the_old_city_is_gone_from_what_the_model_is_told(self):
        conversation, _, _ = self.say([('search_artists', {'use_my_city': True})], 'artists in my city', current_city='Surat')
        _, told, results = self.say([('search_artists', {'use_my_city': True})], 'show only highly rated', conversation, current_city='Pune')
        self.assertNotIn('Surat', told)                                    # not in the city line, not in the remembered search
        self.assertIn('"Pune" (selected in the app)', told)
        self.assertIn('"useMyCity":true', told)
        self.assertEqual(results[0][0]['searchedCity'], 'Pune')

    def test_a_named_city_replaces_my_city_and_is_then_the_remembered_one(self):
        conversation, _, _ = self.say([('search_artists', {'use_my_city': True})], 'in my city', current_city='Surat')
        conversation, _, _ = self.say([('search_artists', {'city': 'Ahmedabad'})], 'now show me Ahmedabad', conversation, current_city='Surat')
        self.assertEqual(self.remembered(conversation), {'city': 'Ahmedabad'})

    def test_my_city_after_a_named_city_goes_back_to_the_customers_city(self):
        conversation, _, _ = self.say([('search_artists', {'city': 'Pune'})], 'artists in Pune')
        conversation, told, _ = self.say([('search_artists', {'use_my_city': True})], 'and in my city', conversation, current_city='Surat')
        self.assertEqual(self.remembered(conversation), {'useMyCity': True})
        self.assertNotIn('Pune', self.remembered(conversation).values())

    def test_a_search_that_could_not_run_leaves_the_remembered_search_alone(self):
        conversation, _, _ = self.say([('search_artists', {'use_my_city': True, 'max_price': 5000})], 'in my city under 5000', current_city='Surat')
        _, _, results = self.say([('search_artists', {'use_my_city': True})], 'again', conversation)       # the app sent no city this time
        self.assertTrue(results[0][1])
        self.assertEqual(self.remembered(conversation), {'useMyCity': True, 'maxPrice': 5000.0})


class FiltersAreKeptTest(FollowUpBase):

    def test_the_budget_service_and_rating_survive_a_chain_of_follow_ups(self):
        conversation, _, first = self.say([('search_artists', {'use_my_city': True, 'max_price': 5000})], 'bridal in my city under 5000', current_city='Pune')
        self.assertEqual([a['artistId'] for a in first[0][0]['artists']], [self.other.pk])        # 3500, rated 3.8
        # "only highly rated": the model re-sends the remembered budget and adds the rating
        conversation, told, second = self.say([('search_artists', {'use_my_city': True, 'max_price': 5000, 'min_rating': 4})],
                                              'show only highly rated', conversation, current_city='Pune')
        self.assertIn('"maxPrice":5000.0', told)                                                  # the model was shown the earlier budget
        self.assertEqual(second[0][0]['artists'], [])                                             # 3.8 is under 4
        self.assertEqual(self.remembered(conversation), {'useMyCity': True, 'maxPrice': 5000.0, 'minRating': 4.0})
        # a later search replaces the remembered one wholesale, so a dropped filter is dropped
        conversation, _, third = self.say([('search_artists', {'use_my_city': True, 'max_price': 5000})], 'what about without the rating limit', conversation, current_city='Pune')
        self.assertEqual([a['artistId'] for a in third[0][0]['artists']], [self.other.pk])
        self.assertEqual(self.remembered(conversation), {'useMyCity': True, 'maxPrice': 5000.0})

    def test_the_follow_up_rule_is_in_the_instructions(self):
        _, told, _ = self.say([], 'hello', current_city='Surat')
        for phrase in ('starting point for a follow-up', 'change only what the person just asked for', 'a city they name now replaces it',
                       'means their current city, not the remembered one', '"useMyCity"'):
            self.assertIn(phrase, told)
