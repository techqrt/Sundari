"""Task 1 of the app FAQs: the Faq table (one model for Customer and Artist FAQs, kept apart by user_type)."""
from django.db import IntegrityError, transaction
from django.test import TestCase

from sunndari_apps.chatbot.models import ChatbotFaq
from sunndari_apps.core.models import Faq


def faq(user_type='customer', question='How can I book an artist?', answer='Pick an artist and a package.', **extra):
    return Faq.objects.create(user_type=user_type, question=question, answer=answer, **extra)


class FaqModelTest(TestCase):

    def test_a_new_entry_is_live_and_first_by_default(self):
        entry = faq()
        self.assertEqual((entry.is_active, entry.display_order, entry.category), (True, 0, ''))
        self.assertIsNotNone(entry.created_at)

    def test_the_text_is_kept_exactly_including_lines_and_unicode(self):
        answer = 'Line one.\n\nLine two: ₹1,999 – "quoted" & <b>tag</b>\nગુજરાતી नमस्ते 😊'
        entry = faq(question='  Spaces  & ‘quotes’ ?', answer=answer)
        entry.refresh_from_db()
        self.assertEqual((entry.question, entry.answer), ('  Spaces  & ‘quotes’ ?', answer))

    def test_updating_changes_updated_at_but_not_created_at(self):
        entry = faq()
        created, first = entry.created_at, entry.updated_at
        entry.answer = 'New answer'
        entry.save()
        entry.refresh_from_db()
        self.assertEqual(entry.created_at, created)
        self.assertGreater(entry.updated_at, first)

    def test_the_same_question_twice_in_one_type_is_refused_whatever_its_case(self):
        faq(question='How do I pay?')
        for again in ('How do I pay?', 'how do i pay?', 'HOW DO I PAY?'):
            with self.assertRaises(IntegrityError), transaction.atomic():
                faq(question=again)
        self.assertEqual(Faq.objects.count(), 1)

    def test_the_same_question_may_exist_once_for_each_type(self):
        faq('customer', 'How do I get support?')
        faq('artist', 'How do I get support?')
        self.assertEqual(Faq.objects.filter(question='How do I get support?').count(), 2)

    def test_a_negative_order_is_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            faq(display_order=-1)


class WhatAnAppShowsTest(TestCase):

    def setUp(self):
        self.third = faq('customer', 'Third', display_order=3)
        self.first = faq('customer', 'First', display_order=1)
        self.second_a = faq('customer', 'Second A', display_order=2)
        self.second_b = faq('customer', 'Second B', display_order=2)
        self.hidden = faq('customer', 'Hidden', display_order=0, is_active=False)
        self.artist = faq('artist', 'Artist only', display_order=1)

    def test_only_active_entries_of_that_type_in_display_order_then_id(self):
        shown = [f.question for f in Faq.active_for('customer')]
        self.assertEqual(shown, ['First', 'Second A', 'Second B', 'Third'])
        self.assertEqual([f.question for f in Faq.active_for('artist')], ['Artist only'])

    def test_an_unknown_type_shows_nothing(self):
        self.assertEqual(list(Faq.active_for('admin')), [])

    def test_one_entry_is_found_only_for_its_own_type_and_only_while_active(self):
        self.assertEqual(Faq.get_active('customer', self.first.faq_id), self.first)
        self.assertIsNone(Faq.get_active('artist', self.first.faq_id))            # a customer entry is invisible to the artist app
        self.assertIsNone(Faq.get_active('customer', self.artist.faq_id))
        self.assertIsNone(Faq.get_active('customer', self.hidden.faq_id))          # switched off
        self.assertIsNone(Faq.get_active('customer', 999999))

    def test_switching_an_entry_off_and_on_changes_what_is_shown(self):
        Faq.objects.filter(pk=self.first.pk).update(is_active=False)
        self.assertNotIn('First', [f.question for f in Faq.active_for('customer')])
        Faq.objects.filter(pk=self.first.pk).update(is_active=True)
        self.assertIn('First', [f.question for f in Faq.active_for('customer')])

    def test_deleting_one_entry_leaves_every_other_untouched(self):
        self.first.delete()
        self.assertEqual(Faq.objects.filter(user_type='customer').count(), 4)
        self.assertEqual(Faq.objects.filter(user_type='artist').count(), 1)


class TheAssistantsTableIsLeftAloneTest(TestCase):

    def test_the_assistant_faq_and_the_app_faq_are_separate_tables(self):
        ChatbotFaq.objects.create(audience='customer', topic='cancel-booking', title='Cancel', answer='Open the booking.', is_active=True)
        faq(question='How do I cancel?')
        self.assertEqual((ChatbotFaq.objects.count(), Faq.objects.count()), (1, 1))
        self.assertNotEqual(ChatbotFaq._meta.db_table, Faq._meta.db_table)
        self.assertEqual(ChatbotFaq.objects.get().answer, 'Open the booking.')


# ── Task 2: Django admin (Unfold) ─────────────────────────────────────────────────────────────────────────────────

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

LIST, ADD = reverse('admin:core_faq_changelist'), reverse('admin:core_faq_add')


def change_url(entry):
    return reverse('admin:core_faq_change', args=[entry.pk])


class FaqAdminTest(TestCase):

    def setUp(self):
        self.root = get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x')
        self.client.force_login(self.root)

    def form(self, **fields):
        return {'user_type': 'customer', 'category': 'Bookings', 'question': 'How do I book?', 'answer': 'Pick an artist.',
                'display_order': 1, 'is_active': 'on', **fields}

    def test_a_customer_and_an_artist_entry_can_each_be_added(self):
        self.assertEqual(self.client.post(ADD, self.form()).status_code, 302)
        self.assertEqual(self.client.post(ADD, self.form(user_type='artist', question='How do I join?', category='Joining')).status_code, 302)
        self.assertEqual(sorted(Faq.objects.values_list('user_type', 'category')), [('artist', 'Joining'), ('customer', 'Bookings')])

    def test_adding_needs_a_type_a_question_and_an_answer(self):
        for missing in ('user_type', 'question', 'answer'):
            resp = self.client.post(ADD, self.form(**{missing: ''}))
            self.assertEqual(resp.status_code, 200, missing)
            self.assertIn(missing, resp.context['adminform'].form.errors)
        self.assertEqual(Faq.objects.count(), 0)

    def test_a_repeated_question_in_the_same_app_is_refused_with_a_message_not_an_error_page(self):
        faq(question='How do I pay?')
        resp = self.client.post(ADD, self.form(question='how do i pay?'))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['adminform'].form.non_field_errors())
        self.assertEqual(self.client.post(ADD, self.form(user_type='artist', question='how do i pay?')).status_code, 302)    # the other app may

    def test_an_entry_is_edited_and_its_text_kept_exactly(self):
        entry = faq()
        answer = 'First line.\nSecond line – ₹1,999 😊 नमस्ते'
        resp = self.client.post(change_url(entry), self.form(answer=answer, question='Edited?', display_order=7, is_active=''))
        self.assertEqual(resp.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual((entry.question, entry.answer.replace('\r\n', '\n'), entry.display_order, entry.is_active), ('Edited?', answer, 7, False))

    def test_a_saved_entry_cannot_be_moved_to_the_other_app(self):
        entry = faq('customer')
        self.client.post(change_url(entry), self.form(user_type='artist'))
        entry.refresh_from_db()
        self.assertEqual(entry.user_type, 'customer')
        self.assertIn('user_type', self.client.get(change_url(entry)).context['adminform'].readonly_fields)

    def test_an_entry_is_deleted_and_nothing_else_is(self):
        gone, kept, other = faq(question='Gone'), faq(question='Kept'), faq('artist', 'Gone')
        self.assertEqual(self.client.post(reverse('admin:core_faq_delete', args=[gone.pk]), {'post': 'yes'}).status_code, 302)
        self.assertEqual(sorted(Faq.objects.values_list('question', flat=True)), ['Gone', 'Kept'])
        self.assertTrue(Faq.objects.filter(pk=other.pk).exists())

    def test_the_list_shows_which_app_each_entry_is_for_and_can_be_searched_and_filtered(self):
        faq('customer', 'Customer thing', 'about weddings', category='Bookings')
        faq('artist', 'Artist thing', 'about payouts', category='Earnings', is_active=False)
        page = self.client.get(LIST)
        self.assertContains(page, 'Customer')
        self.assertContains(page, 'Artist')
        shown = lambda params: sorted(r.question for r in self.client.get(LIST, params).context['cl'].result_list)
        self.assertEqual(shown({}), ['Artist thing', 'Customer thing'])
        self.assertEqual(shown({'user_type__exact': 'artist'}), ['Artist thing'])
        self.assertEqual(shown({'is_active__exact': '0'}), ['Artist thing'])
        self.assertEqual(shown({'category': 'Bookings'}), ['Customer thing'])
        self.assertEqual(shown({'q': 'payouts'}), ['Artist thing'])                 # found by its answer
        self.assertEqual(shown({'q': 'nothing like this'}), [])

    def test_the_list_offers_filters_for_app_active_and_category(self):
        faq('customer', 'Customer thing', category='Bookings')
        titles = [str(spec.title).lower() for spec in self.client.get(LIST).context['cl'].filter_specs]
        self.assertEqual(titles, ['user type', 'is active', 'category'])
        options = {c['display'] for c in self.client.get(LIST).context['cl'].filter_specs[0].choices(self.client.get(LIST).context['cl'])}
        self.assertTrue({'Customer', 'Artist'} <= options)

    def test_order_and_active_can_be_changed_straight_from_the_list(self):
        one, two = faq(question='One', display_order=1), faq(question='Two', display_order=2)
        data = {'form-TOTAL_FORMS': '2', 'form-INITIAL_FORMS': '2', 'form-MIN_NUM_FORMS': '0', 'form-MAX_NUM_FORMS': '1000',
                'form-0-faq_id': one.pk, 'form-0-display_order': '9', 'form-0-is_active': 'on',
                'form-1-faq_id': two.pk, 'form-1-display_order': '2', '_save': 'Save'}
        self.assertEqual(self.client.post(LIST, data).status_code, 302)
        one.refresh_from_db(); two.refresh_from_db()
        self.assertEqual((one.display_order, one.is_active, two.display_order, two.is_active), (9, True, 2, False))

    def test_the_bulk_actions_show_and_hide_only_the_selected_entries_and_log_it(self):
        a, b, c = faq(question='A'), faq(question='B'), faq('artist', 'C')
        self.client.post(LIST, {'action': 'deactivate_selected', '_selected_action': [a.pk, c.pk]})
        self.assertEqual(sorted(Faq.objects.filter(is_active=False).values_list('question', flat=True)), ['A', 'C'])
        self.assertTrue(Faq.objects.get(pk=b.pk).is_active)
        self.client.post(LIST, {'action': 'activate_selected', '_selected_action': [a.pk]})
        self.assertEqual(sorted(Faq.objects.filter(is_active=False).values_list('question', flat=True)), ['C'])
        self.assertTrue(self.root.logentry_set.filter(object_id=str(a.pk), change_message__contains='Shown').exists())

    def test_the_admin_form_is_in_the_unfold_style(self):
        from unfold.admin import ModelAdmin
        from django.contrib import admin
        self.assertIsInstance(admin.site._registry[Faq], ModelAdmin)


class FaqAdminPermissionTest(TestCase):

    def staff(self, *codenames):
        user = get_user_model().objects.create_user(username='staff' + str(len(codenames)), email='s@x.com', password='x', is_staff=True)
        user.user_permissions.set(Permission.objects.filter(content_type__app_label='core', content_type__model='faq', codename__in=codenames))
        client = Client()
        client.force_login(user)
        return client

    def test_signed_out_visitors_are_sent_to_the_login_page_and_change_nothing(self):
        entry = faq()
        self.assertEqual(self.client.get(LIST).status_code, 302)
        self.assertEqual(self.client.post(change_url(entry), {'question': 'Hacked', 'answer': 'x', 'user_type': 'customer'}).status_code, 302)
        self.assertEqual(self.client.post(reverse('admin:core_faq_delete', args=[entry.pk]), {'post': 'yes'}).status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.question, 'How can I book an artist?')

    def test_staff_without_faq_rights_cannot_even_see_the_list(self):
        self.assertEqual(self.staff().get(LIST).status_code, 403)

    def test_staff_who_may_only_view_cannot_add_edit_or_delete(self):
        viewer, entry = self.staff('view_faq'), faq()
        self.assertEqual(viewer.get(LIST).status_code, 200)
        self.assertEqual(viewer.get(ADD).status_code, 403)
        self.assertEqual(viewer.post(change_url(entry), {'question': 'Hacked', 'answer': 'x', 'user_type': 'customer'}).status_code, 403)
        self.assertEqual(viewer.post(reverse('admin:core_faq_delete', args=[entry.pk]), {'post': 'yes'}).status_code, 403)
        self.assertEqual(viewer.post(LIST, {'action': 'deactivate_selected', '_selected_action': [entry.pk]}).status_code, 200)
        entry.refresh_from_db()
        self.assertEqual((entry.question, entry.is_active), ('How can I book an artist?', True))

    def test_staff_who_may_change_can_edit_but_not_delete(self):
        editor, entry = self.staff('view_faq', 'change_faq'), faq()
        self.assertEqual(editor.post(change_url(entry), {'user_type': 'customer', 'question': 'Edited', 'answer': 'a', 'display_order': 0, 'is_active': 'on'}).status_code, 302)
        self.assertEqual(editor.post(reverse('admin:core_faq_delete', args=[entry.pk]), {'post': 'yes'}).status_code, 403)
        entry.refresh_from_db()
        self.assertEqual(entry.question, 'Edited')


# ── Task 3: the public APIs ───────────────────────────────────────────────────────────────────────────────────────

from rest_framework.test import APIClient

from sunndari.constants import Constants
from tests.test_customers import make_artist, make_customer

CUSTOMER_ALL, CUSTOMER_ONE = '/customers/faqs/get_all/', '/customers/faqs/get/'
ARTIST_ALL, ARTIST_ONE = '/artists/faqs/get_all/', '/artists/faqs/get/'


class FaqApiBase(TestCase):

    def setUp(self):
        self.anon = APIClient()
        self.c1 = faq('customer', 'Customer second?', 'C2', display_order=2, category='Payments')
        self.c0 = faq('customer', 'Customer first?', 'C1\nsecond line ₹1,999 नमस्ते', display_order=1, category='Bookings')
        self.c_off = faq('customer', 'Customer hidden?', 'x', display_order=0, is_active=False)
        self.a0 = faq('artist', 'Artist first?', 'A1', display_order=1, category='Joining')
        self.a_off = faq('artist', 'Artist hidden?', 'x', is_active=False)

    def questions(self, url, **params):
        resp = self.anon.get(url, params)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['question'] for row in resp.data['data']['data']]


class FaqListApiTest(FaqApiBase):

    def test_each_app_gets_only_its_own_active_entries_in_display_order(self):
        self.assertEqual(self.questions(CUSTOMER_ALL), ['Customer first?', 'Customer second?'])
        self.assertEqual(self.questions(ARTIST_ALL), ['Artist first?'])

    def test_no_login_is_needed_and_a_bad_or_expired_token_is_ignored(self):
        self.assertEqual(self.anon.get(CUSTOMER_ALL).status_code, 200)
        self.assertEqual(self.anon.get(ARTIST_ALL, HTTP_AUTHORIZATION='Bearer junk').status_code, 200)

    def test_a_bad_or_expired_token_is_ignored_on_every_endpoint(self):
        for url, params in ((CUSTOMER_ALL, {}), (ARTIST_ALL, {}), (CUSTOMER_ONE, {'faq_id': self.c0.faq_id}), (ARTIST_ONE, {'faq_id': self.a0.faq_id})):
            for header in ('Bearer junk', 'Bearer ', 'Token x', 'Basic Zm9vOmJhcg=='):
                self.assertEqual(self.anon.get(url, params, HTTP_AUTHORIZATION=header).status_code, 200, (url, header))

    def test_a_signed_in_customer_or_artist_may_read_either_app_list_and_still_sees_only_that_apps_entries(self):
        customer, _ = make_customer(phone_number='+919400000901')
        artist, _, _ = make_artist(phone_number='+919400000902')
        self.assertEqual([r['question'] for r in customer.get(CUSTOMER_ALL).data['data']['data']], ['Customer first?', 'Customer second?'])
        self.assertEqual([r['question'] for r in artist.get(ARTIST_ALL).data['data']['data']], ['Artist first?'])

    def test_the_response_uses_the_usual_envelope_and_shows_only_the_app_fields(self):
        resp = self.anon.get(CUSTOMER_ALL)
        self.assertEqual((resp.data['status'], resp.data['message']), (True, Constants.data_get))
        self.assertEqual((resp.data['data']['presentPage'], resp.data['data']['totalPage']), (1, 1))
        row = resp.data['data']['data'][0]
        self.assertEqual(set(row), {'faqId', 'category', 'question', 'answer', 'displayOrder'})
        self.assertEqual((row['faqId'], row['category'], row['displayOrder']), (self.c0.faq_id, 'Bookings', 1))
        self.assertEqual(row['answer'], 'C1\nsecond line ₹1,999 नमस्ते')              # kept exactly, line breaks and all

    def test_an_empty_list_is_a_normal_answer(self):
        Faq.objects.filter(user_type='artist').delete()
        resp = self.anon.get(ARTIST_ALL)
        self.assertEqual((resp.status_code, resp.data['data']['data'], resp.data['data']['totalPage']), (200, [], 1))

    def test_entries_switched_on_or_off_in_the_admin_show_up_straight_away(self):
        Faq.objects.filter(pk=self.c_off.pk).update(is_active=True)
        self.assertEqual(self.questions(CUSTOMER_ALL)[0], 'Customer hidden?')
        Faq.objects.filter(pk=self.c0.pk).update(display_order=9)
        self.assertEqual(self.questions(CUSTOMER_ALL)[-1], 'Customer first?')

    def test_paging_and_searching(self):
        for n in range(5):
            faq('customer', f'Extra {n}?', 'about wallets' if n == 3 else 'filler', display_order=10 + n)
        resp = self.anon.get(CUSTOMER_ALL, {'limit': 3})
        self.assertEqual((len(resp.data['data']['data']), resp.data['data']['totalPage']), (3, 3))
        self.assertEqual(len(self.anon.get(CUSTOMER_ALL, {'limit': 3, 'page_num': 3}).data['data']['data']), 1)
        self.assertEqual(self.anon.get(CUSTOMER_ALL, {'limit': 3, 'page_num': 4}).status_code, 400)
        self.assertEqual(self.questions(CUSTOMER_ALL, search_key='wallets'), ['Extra 3?'])
        self.assertEqual(self.questions(CUSTOMER_ALL, search_key='PAYMENTS'), ['Customer second?'])        # by category, any case
        self.assertEqual(self.questions(CUSTOMER_ALL, search_key='nothing like it'), [])
        self.assertEqual(self.questions(CUSTOMER_ALL, search_key='hidden'), [])                           # inactive is never found

    def test_bad_paging_values_are_refused(self):
        for bad in ({'page_num': 0}, {'page_num': 'x'}, {'limit': 0}, {'limit': 201}, {'limit': 'x'}, {'search_key': 'x' * 101}):
            self.assertEqual(self.anon.get(CUSTOMER_ALL, bad).status_code, 400, bad)

    def test_the_lists_are_read_only(self):
        for url in (CUSTOMER_ALL, CUSTOMER_ONE, ARTIST_ALL, ARTIST_ONE):
            for method in ('post', 'put', 'patch', 'delete'):
                self.assertEqual(getattr(self.anon, method)(url, {'question': 'x'}, format='json').status_code, 405, (url, method))
        self.assertEqual(Faq.objects.count(), 5)

    def test_a_search_with_sql_or_wildcard_characters_is_just_text(self):
        for text in ("'; DROP TABLE faqs; --", '%', '_', '\\', '<script>'):
            self.assertEqual(self.questions(CUSTOMER_ALL, search_key=text), [])
        self.assertEqual(Faq.objects.count(), 5)


class FaqOneApiTest(FaqApiBase):

    def test_one_entry_is_returned_by_id(self):
        resp = self.anon.get(CUSTOMER_ONE, {'faq_id': self.c0.faq_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data'], {'faqId': self.c0.faq_id, 'category': 'Bookings', 'question': 'Customer first?',
                                             'answer': 'C1\nsecond line ₹1,999 नमस्ते', 'displayOrder': 1})
        self.assertEqual(self.anon.get(ARTIST_ONE, {'faq_id': self.a0.faq_id}).data['data']['question'], 'Artist first?')

    def test_an_entry_of_the_other_app_an_inactive_one_and_an_unknown_one_all_look_the_same(self):
        for url, faq_id in ((CUSTOMER_ONE, self.a0.faq_id), (ARTIST_ONE, self.c0.faq_id), (CUSTOMER_ONE, self.c_off.faq_id),
                            (ARTIST_ONE, self.a_off.faq_id), (CUSTOMER_ONE, 999999)):
            resp = self.anon.get(url, {'faq_id': faq_id})
            self.assertEqual(resp.status_code, 400, (url, faq_id))
            self.assertIn(Constants.data_no_match, resp.data['message'])

    def test_a_missing_or_malformed_id_is_a_validation_error(self):
        for bad in ({}, {'faq_id': ''}, {'faq_id': 'abc'}, {'faq_id': 0}, {'faq_id': -1}, {'faq_id': 1.5}, {'faq_id': 10 ** 30}, {'faq_id': '1; DROP TABLE faqs'}):
            resp = self.anon.get(CUSTOMER_ONE, bad)
            self.assertEqual(resp.status_code, 400, bad)
            self.assertEqual(resp.data['message'], Constants.validation_error, bad)


class FaqApiRegressionTest(FaqApiBase):

    def test_other_public_and_signed_in_endpoints_still_behave(self):
        self.assertEqual(self.anon.get('/core/pages/get/').status_code, 200)
        self.assertEqual(self.anon.get('/core/brands/get_all/').status_code, 401)        # still needs a login
        self.assertEqual(self.anon.get('/customers/bookings/get_all/').status_code, 401)
        customer, _ = make_customer(phone_number='+919400000903')
        self.assertEqual(customer.get('/customers/bookings/get_all/').status_code, 200)

    def test_the_documentation_lists_the_four_endpoints_as_public(self):
        schema = self.anon.get('/api/schema/', {'format': 'json'}).json()
        for path in (CUSTOMER_ALL, CUSTOMER_ONE, ARTIST_ALL, ARTIST_ONE):
            self.assertIn('get', schema['paths'][path], path)
            security = schema['paths'][path]['get'].get('security')
            self.assertTrue(not security or {} in security, f'{path} is documented as needing a login: {security}')


# ── Task 4: the importer ──────────────────────────────────────────────────────────────────────────────────────────

import os
import tempfile
import zipfile
from io import StringIO
from unittest import skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from xml.sax.saxutils import escape

from sunndari_apps.core.faq_import import FaqDocumentError, parse_faq_document

REAL_CUSTOMER, REAL_ARTIST = 'docs/SUNNDARI_Customer_FAQs_Hinglish.docx', 'docs/SUNNDARI_Artist_FAQs_Hinglish.docx'
NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def make_docx(*paragraphs):
    """A minimal .docx: each paragraph is (style, text); a '\\n' in the text becomes a line break."""
    def runs(text):
        return '<w:br/>'.join(f'<w:r><w:t xml:space="preserve">{escape(part)}</w:t></w:r>' for part in text.split('\n'))
    body = ''.join(f'<w:p>{"<w:pPr><w:pStyle w:val=%r/></w:pPr>" % style if style else ""}{runs(text)}</w:p>'.replace("'", '"') for style, text in paragraphs)
    handle = tempfile.NamedTemporaryFile(suffix='.docx', delete=False)
    handle.close()
    with zipfile.ZipFile(handle.name, 'w') as docx:
        docx.writestr('word/document.xml', f'<?xml version="1.0"?><w:document {NS}><w:body>{body}<w:sectPr/></w:body></w:document>')
    return handle.name


class ImportBase(TestCase):

    def doc(self, *paragraphs):
        path = make_docx(*paragraphs)
        self.addCleanup(os.remove, path)
        return path

    def run_import(self, **options):
        out = StringIO()
        call_command('import_faqs', stdout=out, **options)
        return out.getvalue()

    GOOD = [('Title', 'Customer App FAQs'), ('', 'intro line'), ('Heading1', 'About'),
            ('', 'C-001  |  What is SUNNDARI?'), ('', 'Find and book makeup artists.'),
            ('', 'C-002  |  Is the app free?'), ('', 'Yes.\nPaid services have charges.'),
            ('Heading1', 'Payments'), ('', 'C-003  |  How do I pay?'), ('', 'By UPI ₹1,999 – नमस्ते 😊'),
            ('Heading1', 'Developer handover notes'), ('', 'Import the JSON files. C-999  |  not a question')]


class ReadingADocumentTest(ImportBase):

    def test_entries_come_out_in_order_with_category_exact_text_and_no_handover_notes(self):
        entries = parse_faq_document(self.doc(*self.GOOD), 'customer')
        self.assertEqual([(e.doc_id, e.category, e.question) for e in entries],
                         [('C-001', 'About', 'What is SUNNDARI?'), ('C-002', 'About', 'Is the app free?'), ('C-003', 'Payments', 'How do I pay?')])
        self.assertEqual(entries[1].answer, 'Yes.\nPaid services have charges.')
        self.assertEqual(entries[2].answer, 'By UPI ₹1,999 – नमस्ते 😊')

    def test_an_answer_over_several_paragraphs_is_kept_as_lines(self):
        doc = self.doc(('Heading1', 'A'), ('', 'C-001  |  Q?'), ('', 'First paragraph.'), ('', 'Second paragraph.'))
        self.assertEqual(parse_faq_document(doc, 'customer')[0].answer, 'First paragraph.\nSecond paragraph.')

    def test_every_problem_is_reported_at_once(self):
        doc = self.doc(('Heading1', 'A'), ('', 'C-001  |  No answer here?'), ('', 'C-002  |  Same?'), ('', 'x'), ('', 'C-003  |  same?'), ('', 'y'),
                       ('', 'A-004  |  Wrong app?'), ('', 'z'), ('', 'C-002  |  ' + 'q' * 501), ('', 'w'))
        with self.assertRaises(FaqDocumentError) as caught:
            parse_faq_document(doc, 'customer')
        text = ' | '.join(caught.exception.problems)
        for expected in ('C-001 has no answer', 'repeats an earlier question', 'A-004 does not belong', 'C-002 appears twice', 'longer than 500'):
            self.assertIn(expected, text)

    def test_a_document_with_no_questions_and_a_file_that_is_not_a_document_are_refused(self):
        with self.assertRaises(FaqDocumentError):
            parse_faq_document(self.doc(('Title', 'Nothing here')), 'customer')
        junk = tempfile.NamedTemporaryFile(suffix='.docx', delete=False)
        junk.write(b'not a zip'); junk.close()
        self.addCleanup(os.remove, junk.name)
        with self.assertRaises(FaqDocumentError):
            parse_faq_document(junk.name, 'customer')


class ImportCommandTest(ImportBase):

    def test_everything_is_added_live_with_category_and_document_order(self):
        self.run_import(customer=self.doc(*self.GOOD))
        rows = list(Faq.objects.order_by('display_order').values_list('user_type', 'category', 'question', 'display_order', 'is_active'))
        self.assertEqual(rows, [('customer', 'About', 'What is SUNNDARI?', 10, True), ('customer', 'About', 'Is the app free?', 20, True),
                                ('customer', 'Payments', 'How do I pay?', 30, True)])
        self.assertEqual(Faq.objects.get(question='Is the app free?').answer, 'Yes.\nPaid services have charges.')

    def test_running_it_twice_adds_nothing_the_second_time(self):
        path = self.doc(*self.GOOD)
        self.run_import(customer=path)
        again = self.run_import(customer=path)
        self.assertEqual(Faq.objects.count(), 3)
        self.assertIn('0 added', again)
        self.assertIn('3 already there', again)

    def test_edits_made_in_the_admin_survive_a_second_run_and_are_reported(self):
        path = self.doc(*self.GOOD)
        self.run_import(customer=path)
        Faq.objects.filter(question='How do I pay?').update(answer='Edited by an admin', is_active=False, display_order=99)
        out = self.run_import(customer=path)
        edited = Faq.objects.get(question='How do I pay?')
        self.assertEqual((edited.answer, edited.is_active, edited.display_order), ('Edited by an admin', False, 99))
        self.assertIn('C-003', out)

    def test_a_question_that_exists_in_another_case_is_not_added_again(self):
        faq('customer', 'what is sunndari?', 'My own answer')
        self.run_import(customer=self.doc(*self.GOOD))
        self.assertEqual(Faq.objects.filter(user_type='customer').count(), 3)
        self.assertEqual(Faq.objects.get(question='what is sunndari?').answer, 'My own answer')

    def test_a_dry_run_saves_nothing_but_reports_what_it_would_add(self):
        out = self.run_import(customer=self.doc(*self.GOOD), dry_run=True)
        self.assertEqual(Faq.objects.count(), 0)
        self.assertIn('3 would be added', out)

    def test_customer_and_artist_documents_go_to_their_own_app_and_the_same_question_may_be_in_both(self):
        artist = self.doc(('Heading1', 'Support'), ('', 'A-001  |  What is SUNNDARI?'), ('', 'For artists.'))
        self.run_import(customer=self.doc(*self.GOOD), artist=artist)
        self.assertEqual(Faq.objects.filter(user_type='artist').count(), 1)
        self.assertEqual(Faq.objects.filter(user_type='customer').count(), 3)
        self.assertEqual(Faq.objects.get(user_type='artist').answer, 'For artists.')

    def test_a_document_given_for_the_wrong_app_is_refused_and_nothing_is_saved(self):
        with self.assertRaises(CommandError) as caught:
            self.run_import(artist=self.doc(*self.GOOD))
        self.assertIn('does not belong in the artist document', str(caught.exception))
        self.assertEqual(Faq.objects.count(), 0)

    def test_one_bad_document_stops_the_good_one_too(self):
        bad = self.doc(('Heading1', 'A'), ('', 'A-001  |  No answer?'))
        with self.assertRaises(CommandError):
            self.run_import(customer=self.doc(*self.GOOD), artist=bad)
        self.assertEqual(Faq.objects.count(), 0)

    def test_it_needs_at_least_one_document_and_the_file_must_exist(self):
        with self.assertRaises(CommandError):
            self.run_import()
        with self.assertRaises(CommandError) as caught:
            self.run_import(customer='/no/such/file.docx')
        self.assertIn('was not found', str(caught.exception))
        with self.assertRaises(CommandError) as caught:
            self.run_import(customer=tempfile.gettempdir())
        self.assertIn('not a readable', str(caught.exception))

    def test_the_assistants_table_is_never_touched(self):
        ChatbotFaq.objects.create(audience='customer', topic='t', title='T', answer='a', is_active=True)
        self.run_import(customer=self.doc(*self.GOOD))
        self.assertEqual((ChatbotFaq.objects.count(), ChatbotFaq.objects.get().answer), (1, 'a'))

    def test_what_is_imported_is_what_the_public_api_serves(self):
        self.run_import(customer=self.doc(*self.GOOD))
        rows = APIClient().get(CUSTOMER_ALL).data['data']['data']
        self.assertEqual([r['question'] for r in rows], ['What is SUNNDARI?', 'Is the app free?', 'How do I pay?'])
        self.assertEqual(rows[1]['answer'], 'Yes.\nPaid services have charges.')


@skipUnless(os.path.exists(REAL_CUSTOMER) and os.path.exists(REAL_ARTIST), 'the two FAQ documents are not in docs/')
class TheRealDocumentsTest(ImportBase):

    def test_the_two_supplied_documents_load_completely_live_and_keep_their_text(self):
        out = self.run_import(customer=REAL_CUSTOMER, artist=REAL_ARTIST)
        self.assertEqual((Faq.objects.filter(user_type='customer').count(), Faq.objects.filter(user_type='artist').count()), (94, 70))
        self.assertEqual(Faq.objects.filter(is_active=False).count(), 0)
        self.assertEqual(Faq.objects.filter(user_type='customer').values('category').distinct().count(), 12)
        first = Faq.objects.filter(user_type='customer').order_by('display_order').first()
        self.assertEqual((first.category, first.question), ('About', 'SUNNDARI kya hai?'))
        last = Faq.objects.filter(user_type='artist').order_by('display_order').last()
        self.assertEqual(last.question, 'Booking dispute kaise report karun?')
        self.assertNotIn('Import the two JSON', last.answer)               # the handover notes are not part of the last answer
        self.assertFalse(Faq.objects.filter(answer__icontains='Developer handover').exists())
        self.assertEqual(self.run_import(customer=REAL_CUSTOMER, artist=REAL_ARTIST).count('0 added'), 2)

    def test_the_apps_then_show_every_entry_from_one_call(self):
        self.run_import(customer=REAL_CUSTOMER, artist=REAL_ARTIST)
        anon = APIClient()
        self.assertEqual(len(anon.get(CUSTOMER_ALL).data['data']['data']), 94)
        self.assertEqual(len(anon.get(ARTIST_ALL).data['data']['data']), 70)
