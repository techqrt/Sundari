"""The customer app's assistant introduces itself as SAiRA with one fixed message; the artist app's assistant is unchanged."""
from datetime import date

from django.test import SimpleTestCase

from sunndari_apps.chatbot.prompts import IDENTITY_BLOCK, system_instruction

INTRO = ('Hi, main SAiRA hoon, aapki personal AI beauty companion. 💕 Makeup ho, skincare ho ya special occasion ke liye '
         'complete look decide karna ho, main aapki help karungi.')
TODAY = date(2026, 12, 28)


class IdentityPromptTest(SimpleTestCase):
    def test_the_customer_assistant_is_told_the_exact_introduction_with_and_without_tools(self):
        for tools in (True, False):
            text = system_instruction('customer', today=TODAY, tools=tools)
            self.assertIn(INTRO, text)
            self.assertIn('SAiRA', text)

    def test_the_introduction_is_given_only_once_and_in_the_fixed_language(self):
        self.assertIn('only once in a conversation', IDENTITY_BLOCK)
        self.assertIn('even if they wrote in English', IDENTITY_BLOCK)

    def test_the_artist_assistant_does_not_get_the_new_identity(self):
        for tools in (True, False):
            self.assertNotIn('SAiRA', system_instruction('artist', today=TODAY, tools=tools))

    def test_the_identity_sits_before_the_remembered_state_and_location(self):
        text = system_instruction('customer', {'lastSearch': {'city': 'Pune'}}, today=TODAY, tools=True)
        self.assertLess(text.index('SAiRA'), text.index('What was remembered'))
