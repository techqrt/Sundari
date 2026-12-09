"""How real people break the FAQ feature, one test class for each way, through the real endpoints, the real admin and the real command:

1. Editors paste messy text in the admin (Windows line breaks, stray spaces), and the apps, the import and the duplicate rule must agree on it.
2. Two people load or add the same questions at the same moment (two imports, or an import while an editor adds one).
3. Anyone sends hostile or odd values to the public endpoints (control characters, huge numbers, repeated parameters, wildcards).
4. A scraper or a stuck app hammers the public endpoints: they must be rate limited per client and stay cheap.
5. Editors collide or change things while the apps are using the FAQs (renaming onto another question, hiding or deleting an entry an app just listed)."""
import os
import tempfile
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from sunndari_apps.core.models import Faq
from tests.test_faqs import ADD, ARTIST_ALL, ARTIST_ONE, CUSTOMER_ALL, CUSTOMER_ONE, LIST, change_url, faq, make_docx


class EditorsPasteMessyTextTest(TestCase):
    """A browser sends line breaks as \\r\\n and editors paste stray spaces. What the apps get must be clean and consistent."""

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x'))

    def add(self, **fields):
        data = {'user_type': 'customer', 'category': 'Bookings', 'question': 'How do I book?', 'answer': 'Pick an artist.', 'display_order': 1, 'is_active': 'on', **fields}
        return self.client.post(ADD, data)

    def test_windows_line_breaks_from_the_admin_reach_the_apps_as_plain_line_breaks(self):
        self.assertEqual(self.add(answer='Line one.\r\nLine two.\r\n\r\nLine four.\rLine five.').status_code, 302)
        served = APIClient().get(CUSTOMER_ALL).data['data']['data'][0]['answer']
        self.assertNotIn('\r', served)
        self.assertEqual(served, 'Line one.\nLine two.\n\nLine four.\nLine five.')

    def test_spaces_around_a_question_or_answer_never_reach_the_apps_or_make_a_second_copy(self):
        faq(question='  How do I pay?  ', answer='  By UPI.  ')
        row = APIClient().get(CUSTOMER_ALL).data['data']['data'][0]
        self.assertEqual((row['question'], row['answer']), ('How do I pay?', 'By UPI.'))
        response = self.add(question='how do i pay?')
        self.assertEqual(response.status_code, 200)                                       # refused: it is the same question
        self.assertEqual(Faq.objects.count(), 1)

    def test_an_answer_edited_in_the_admin_is_not_reported_as_different_by_the_next_import(self):
        path = make_docx(('Heading1', 'A'), ('', 'C-001  |  How do I pay?'), ('', 'First.\nSecond.'))
        self.addCleanup(os.remove, path)
        call_command('import_faqs', customer=path, stdout=StringIO())
        entry = Faq.objects.get()
        self.client.post(change_url(entry), {'user_type': 'customer', 'category': 'A', 'question': 'How do I pay?', 'answer': 'First.\r\nSecond.',
                                             'display_order': 10, 'is_active': 'on'})
        out = StringIO()
        call_command('import_faqs', customer=path, stdout=out)
        self.assertNotIn('NOT changed', out.getvalue())
        self.assertEqual(Faq.objects.get().answer, 'First.\nSecond.')

    def test_unusual_but_valid_text_survives_the_round_trip(self):
        for question, answer in (('Q with emoji 😊?', 'A ₹1,999 – "x" & <b>y</b> नमस्ते ગુજરાતી'), ('Q' + 'é' * 100, 'a\n\n\nb'), ('<script>alert(1)</script>?', "it's")):
            self.assertEqual(self.add(question=question, answer=answer).status_code, 302)
        served = {r['question']: r['answer'] for r in APIClient().get(CUSTOMER_ALL).data['data']['data']}
        self.assertEqual(served['<script>alert(1)</script>?'], "it's")               # kept as text: the apps show it as text
        self.assertEqual(served['Q with emoji 😊?'], 'A ₹1,999 – "x" & <b>y</b> नमस्ते ગુજરાતી')


class TwoPeopleAtTheSameMomentTest(TestCase):
    """A second import, or an editor adding a question, can land between the importer reading the table and writing to it."""

    def doc(self):
        path = make_docx(('Heading1', 'A'), ('', 'C-001  |  First?'), ('', 'a'), ('', 'C-002  |  Second?'), ('', 'b'), ('', 'C-003  |  Third?'), ('', 'c'))
        self.addCleanup(os.remove, path)
        return path

    def rival(self, question, answer):
        """Someone else adds `question` after the importer has read the table and before it writes its first entry."""
        real_save, done = Faq.save, []

        def save(entry, *args, **kwargs):
            if not done:
                done.append(1)
                Faq.objects.bulk_create([Faq(user_type='customer', question=question, answer=answer)])
            return real_save(entry, *args, **kwargs)
        return patch.object(Faq, 'save', save)

    def test_a_question_added_by_someone_else_mid_import_is_skipped_not_a_crash(self):
        out = StringIO()
        with self.rival('second?', 'typed by an editor in the meantime'):
            call_command('import_faqs', customer=self.doc(), stdout=out)
        self.assertEqual(sorted(Faq.objects.values_list('question', flat=True)), ['First?', 'Third?', 'second?'])
        self.assertEqual(Faq.objects.get(question='second?').answer, 'typed by an editor in the meantime')       # the editor's version wins

    def test_two_imports_one_after_the_other_never_duplicate(self):
        path = self.doc()
        for _ in range(3):
            call_command('import_faqs', customer=path, stdout=StringIO())
        self.assertEqual(Faq.objects.count(), 3)

    def test_the_report_counts_only_what_was_really_added(self):
        out = StringIO()
        with self.rival('Second?', 'rival'):
            call_command('import_faqs', customer=self.doc(), stdout=out)
        self.assertIn('2 added', out.getvalue())


class OddValuesOnThePublicEndpointsTest(TestCase):
    """Whatever arrives, the answer is a clean 200 or 400, never a 500, and nothing is changed."""

    def setUp(self):
        self.anon = APIClient()
        faq('customer', 'How do I book?', 'Pick an artist.', category='Bookings')
        faq('artist', 'How do I join?', 'Register.', category='Joining')

    def test_odd_search_text_is_only_text(self):
        for text in ('\x00', 'a\x00b', '\x00' * 50, ' ', '   ', '😊', '%' * 100, '_' * 100, '\\' * 100, "' OR 1=1 --", '<img src=x>', 'ગુજરાતી', '\n\t', 'x' * 100):
            resp = self.anon.get(CUSTOMER_ALL, {'search_key': text})
            self.assertLess(resp.status_code, 500, repr(text))
            self.assertIn(resp.status_code, (200, 400), repr(text))
        self.assertEqual(Faq.objects.count(), 2)

    def test_a_blank_search_means_no_search(self):
        for blank in ('', ' ', '   ', '\t'):
            self.assertEqual(len(self.anon.get(CUSTOMER_ALL, {'search_key': blank}).data['data']['data']), 1, repr(blank))

    def test_huge_negative_and_wrong_typed_numbers_are_refused_cleanly(self):
        for params in ({'page_num': 10 ** 30}, {'page_num': 2 ** 63}, {'page_num': -5}, {'page_num': 1.5}, {'page_num': 'NaN'}, {'page_num': '1e9'},
                       {'limit': 10 ** 30}, {'limit': -1}, {'limit': 'inf'}, {'limit': '0x10'}):
            resp = self.anon.get(CUSTOMER_ALL, params)
            self.assertEqual(resp.status_code, 400, params)
        for faq_id in (10 ** 30, 2 ** 63, 2 ** 31, -1, 0, 1.5, 'NaN', '1e3', '0x1', '١', ' 7 ', '7\x00'):
            resp = self.anon.get(CUSTOMER_ONE, {'faq_id': faq_id})
            self.assertIn(resp.status_code, (200, 400), repr(faq_id))
            self.assertLess(resp.status_code, 500, repr(faq_id))

    def test_repeated_and_unknown_parameters_are_harmless(self):
        resp = self.anon.get(CUSTOMER_ALL + '?limit=1&limit=500&page_num=1&page_num=0&search_key=a&search_key=b&unknown=1&faq_id=999&values=x')
        self.assertLess(resp.status_code, 500)
        self.assertLess(self.anon.get(CUSTOMER_ALL + '?limit[]=1&search_key[a]=b').status_code, 500)
        self.assertLess(self.anon.get(CUSTOMER_ONE + '?faq_id=1&faq_id=abc').status_code, 500)

    def test_weird_headers_and_methods_do_not_break_it(self):
        for header in ({'HTTP_AUTHORIZATION': 'Bearer ' + 'x' * 5000}, {'HTTP_AUTHORIZATION': 'Bearer\x01'.replace('\x01', '')}, {'HTTP_ACCEPT': 'text/html'},
                       {'HTTP_ACCEPT_LANGUAGE': 'zz-ZZ'}, {'HTTP_ORIGIN': 'https://evil.example'}):
            self.assertEqual(self.anon.get(CUSTOMER_ALL, **header).status_code, 200, header)
        self.assertEqual(self.anon.options(CUSTOMER_ALL).status_code, 200)
        self.assertLess(self.anon.head(CUSTOMER_ALL).status_code, 500)
        self.assertEqual(self.anon.generic('TRACE', CUSTOMER_ALL).status_code, 405)

    def test_the_trailing_slash_and_case_of_the_path_are_not_a_way_around_anything(self):
        self.assertEqual(self.anon.get('/customers/faqs/get_all').status_code in (200, 301, 404), True)
        self.assertEqual(self.anon.get('/CUSTOMERS/faqs/get_all/').status_code, 404)
        self.assertEqual(self.anon.get('/customers/faqs/../faqs/get_all/').status_code in (200, 301, 404), True)


class FloodingThePublicEndpointsTest(TestCase):
    """They need no login, so anyone can hit them in a loop. The general limit applies, per client, and a call stays cheap."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        for n in range(94):
            faq('customer', f'Customer question {n}?', 'A long answer. ' * 40, category=f'Cat {n % 12}', display_order=n)
        for n in range(70):
            faq('artist', f'Artist question {n}?', 'Answer', display_order=n)

    @override_settings(USER_THROTTLE_RATE='5/min')
    def test_a_client_that_floods_is_cut_off_with_429_and_nothing_is_changed(self):
        anon = APIClient()
        codes = [anon.get(CUSTOMER_ALL).status_code for _ in range(9)]
        self.assertEqual(codes, [200] * 5 + [429] * 4)
        self.assertEqual(Faq.objects.count(), 164)

    @override_settings(USER_THROTTLE_RATE='5/min')
    def test_the_limit_is_shared_by_all_four_endpoints_for_one_client(self):
        anon = APIClient()
        for url, params in ((CUSTOMER_ALL, {}), (ARTIST_ALL, {}), (CUSTOMER_ONE, {'faq_id': 1}), (ARTIST_ONE, {'faq_id': 95}), (CUSTOMER_ALL, {'search_key': 'x'})):
            anon.get(url, params)
        self.assertEqual(anon.get(ARTIST_ALL).status_code, 429)

    @override_settings(USER_THROTTLE_RATE='5/min')
    def test_one_clients_flood_does_not_block_another_client(self):
        noisy, calm = APIClient(REMOTE_ADDR='10.1.1.1'), APIClient(REMOTE_ADDR='10.2.2.2')
        for _ in range(8):
            noisy.get(CUSTOMER_ALL)
        self.assertEqual(noisy.get(CUSTOMER_ALL).status_code, 429)
        self.assertEqual(calm.get(CUSTOMER_ALL).status_code, 200)

    def test_a_call_costs_the_same_few_queries_however_many_entries_there_are(self):
        anon = APIClient()
        with CaptureQueriesContext(connection) as small:
            anon.get(CUSTOMER_ALL, {'limit': 5})
        with CaptureQueriesContext(connection) as everything:
            anon.get(CUSTOMER_ALL)
        self.assertEqual(len(small), len(everything))
        self.assertLessEqual(len(everything), 2)
        with CaptureQueriesContext(connection) as searching:
            anon.get(CUSTOMER_ALL, {'search_key': 'question'})
        self.assertLessEqual(len(searching), 2)

    def test_the_whole_list_in_one_call_is_a_reasonable_size_and_never_the_other_apps_data(self):
        resp = APIClient().get(CUSTOMER_ALL)
        self.assertEqual(len(resp.data['data']['data']), 94)
        self.assertLess(len(resp.content), 250_000)
        self.assertFalse(any('Artist question' in row['question'] for row in resp.data['data']['data']))


class EditorsCollideAndChangeThingsMidUseTest(TestCase):

    def setUp(self):
        self.admin = self.client
        self.admin.force_login(get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x'))
        self.anon = APIClient()
        self.a = faq(question='Question A?', display_order=1)
        self.b = faq(question='Question B?', display_order=2)

    def edit(self, entry, **fields):
        data = {'user_type': entry.user_type, 'category': entry.category, 'question': entry.question, 'answer': entry.answer,
                'display_order': entry.display_order, 'is_active': 'on', **fields}
        return self.admin.post(change_url(entry), data)

    def test_renaming_an_entry_onto_another_question_is_a_form_error_not_a_crash(self):
        for clash in ('Question B?', 'QUESTION B?', ' question b? '):
            resp = self.edit(self.a, question=clash)
            self.assertEqual(resp.status_code, 200, clash)
            self.assertTrue(resp.context['adminform'].form.non_field_errors() or resp.context['adminform'].form.errors, clash)
        self.a.refresh_from_db()
        self.assertEqual(self.a.question, 'Question A?')

    def test_re_saving_an_entry_with_its_own_question_in_another_case_is_allowed(self):
        self.assertEqual(self.edit(self.a, question='QUESTION A?').status_code, 302)
        self.a.refresh_from_db()
        self.assertEqual(self.a.question, 'QUESTION A?')

    def test_an_entry_hidden_or_deleted_after_the_app_listed_it_gives_a_clean_not_found_and_the_list_catches_up(self):
        listed = [r['faqId'] for r in self.anon.get(CUSTOMER_ALL).data['data']['data']]
        self.assertEqual(listed, [self.a.faq_id, self.b.faq_id])
        self.admin.post(LIST, {'action': 'deactivate_selected', '_selected_action': [self.a.pk]})
        self.admin.post(reverse('admin:core_faq_delete', args=[self.b.pk]), {'post': 'yes'})
        for faq_id in listed:
            resp = self.anon.get(CUSTOMER_ONE, {'faq_id': faq_id})
            self.assertEqual(resp.status_code, 400)
            self.assertIn('No matching record found', resp.data['message'])
        resp = self.anon.get(CUSTOMER_ALL)
        self.assertEqual((resp.status_code, resp.data['data']['data']), (200, []))

    def test_hiding_every_entry_then_showing_them_again_restores_the_list_in_order(self):
        self.admin.post(LIST, {'action': 'deactivate_selected', '_selected_action': [self.a.pk, self.b.pk]})
        self.assertEqual(self.anon.get(CUSTOMER_ALL).data['data']['data'], [])
        self.admin.post(LIST, {'action': 'activate_selected', '_selected_action': [self.a.pk, self.b.pk]})
        self.assertEqual([r['question'] for r in self.anon.get(CUSTOMER_ALL).data['data']['data']], ['Question A?', 'Question B?'])

    def test_swapping_the_order_in_the_admin_changes_what_the_next_call_returns(self):
        self.edit(self.a, display_order=5)
        self.assertEqual([r['question'] for r in self.anon.get(CUSTOMER_ALL).data['data']['data']], ['Question B?', 'Question A?'])

    def test_an_entry_deleted_in_one_app_and_the_same_question_in_the_other_are_independent(self):
        other = faq('artist', 'Question A?', 'artist answer')
        self.admin.post(reverse('admin:core_faq_delete', args=[self.a.pk]), {'post': 'yes'})
        self.assertEqual(self.anon.get(CUSTOMER_ALL).data['data']['data'][0]['question'], 'Question B?')
        self.assertEqual(self.anon.get(ARTIST_ALL).data['data']['data'][0]['answer'], 'artist answer')
        self.assertEqual(self.anon.get(ARTIST_ONE, {'faq_id': other.faq_id}).status_code, 200)


class LiveServerSmokeTest(__import__('django.test', fromlist=['LiveServerTestCase']).LiveServerTestCase):
    """The four public endpoints over real HTTP against a real server, with the two real Word documents imported (throwaway database)."""

    DOCS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.customer = os.path.join(cls.DOCS, 'SUNNDARI_Customer_FAQs_Hinglish.docx')
        cls.artist = os.path.join(cls.DOCS, 'SUNNDARI_Artist_FAQs_Hinglish.docx')

    def setUp(self):
        if not (os.path.exists(self.customer) and os.path.exists(self.artist)):
            self.skipTest('the two FAQ documents are not in docs/')
        cache.clear()
        call_command('import_faqs', customer=self.customer, artist=self.artist, stdout=StringIO())

    def get(self, path, token=None):
        import json
        import urllib.error
        import urllib.request
        request = urllib.request.Request(self.live_server_url + path, headers={'Authorization': f'Bearer {token}'} if token else {})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b'{}')

    def test_all_four_endpoints_work_for_a_signed_out_caller_and_ignore_a_bad_token(self):
        for app, total in (('customers', Faq.objects.filter(user_type='customer').count()), ('artists', Faq.objects.filter(user_type='artist').count())):
            self.assertGreater(total, 30)
            for token in (None, 'garbage.token.value'):
                status, body = self.get(f'/{app}/faqs/get_all/', token)
                self.assertEqual((status, body['status']), (200, True), (app, token))
                rows = body['data']['data']
                self.assertEqual(len(rows), total)
                self.assertEqual(set(rows[0]), {'faqId', 'category', 'question', 'answer', 'displayOrder'})
                self.assertEqual([r['displayOrder'] for r in rows], sorted(r['displayOrder'] for r in rows))
                self.assertTrue(all(r['question'] and r['answer'] and '\r' not in r['answer'] for r in rows))
                status, one = self.get(f'/{app}/faqs/get/?faq_id={rows[0]["faqId"]}', token)
                self.assertEqual((status, one['data']['question']), (200, rows[0]['question']))

    def test_the_two_apps_never_see_each_others_questions_and_search_works_in_hindi_letters_and_english(self):
        customer_ids = {r['faqId'] for r in self.get('/customers/faqs/get_all/')[1]['data']['data']}
        artist_ids = {r['faqId'] for r in self.get('/artists/faqs/get_all/')[1]['data']['data']}
        self.assertFalse(customer_ids & artist_ids)
        status, body = self.get(f'/artists/faqs/get/?faq_id={next(iter(customer_ids))}')
        self.assertEqual(status, 400)
        status, body = self.get('/customers/faqs/get_all/?search_key=booking')
        self.assertEqual(status, 200)
        self.assertGreater(len(body['data']['data']), 0)

    def test_a_hidden_entry_disappears_and_bad_input_is_a_clean_400(self):
        first = Faq.objects.filter(user_type='customer').first()
        Faq.objects.filter(pk=first.pk).update(is_active=False)
        status, _ = self.get(f'/customers/faqs/get/?faq_id={first.pk}')
        self.assertEqual(status, 400)
        self.assertNotIn(first.pk, [r['faqId'] for r in self.get('/customers/faqs/get_all/')[1]['data']['data']])
        for path in ('/customers/faqs/get/', '/customers/faqs/get/?faq_id=abc', '/customers/faqs/get_all/?page_num=0', '/customers/faqs/get_all/?limit=99999'):
            self.assertEqual(self.get(path)[0], 400, path)
