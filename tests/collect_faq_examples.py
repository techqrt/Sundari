"""Records the real request and response of the four public FAQ calls into docs/tools/faq_examples.json, which
build_faq_guide.py turns into the frontend guide for the FAQs. The FAQs are the two real documents, loaded with import_faqs.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_faq_examples
"""
import json
import os
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from sunndari_apps.core.models import Faq
from tests import collect_round_examples as recorder

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'faq_examples.json')
CUSTOMER_DOC = os.path.join(os.path.dirname(__file__), '..', 'docs', 'SUNNDARI_Customer_FAQs_Hinglish.docx')
ARTIST_DOC = os.path.join(os.path.dirname(__file__), '..', 'docs', 'SUNNDARI_Artist_FAQs_Hinglish.docx')


class CollectFaqExamples(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        recorder.CALLS.clear()
        for method in ('get', 'post', 'put', 'delete'):
            recorder._record(method)

    @classmethod
    def tearDownClass(cls):
        for method, original in recorder._ORIGINALS.items():
            setattr(APIClient, method, original)
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, 'w', encoding='utf-8') as handle:
            json.dump(recorder.CALLS, handle, indent=1, ensure_ascii=False, default=str)
        print(f'RECORDED {len(recorder.CALLS)} calls -> {OUT}')
        for c in recorder.CALLS:
            print(c['method'], c['path'], c['params'] or c['query'] or '', c['status'])
        super().tearDownClass()

    def test_collect(self):
        call_command('import_faqs', customer=CUSTOMER_DOC, artist=ARTIST_DOC, stdout=StringIO())
        anon = APIClient()
        first_customer = Faq.objects.filter(user_type='customer').order_by('display_order').first()
        first_artist = Faq.objects.filter(user_type='artist').order_by('display_order').first()
        refund = Faq.objects.filter(user_type='customer', question__icontains='refund').order_by('display_order').first()

        anon.get('/customers/faqs/get_all/')
        anon.get('/customers/faqs/get_all/', {'search_key': 'refund'})
        anon.get('/customers/faqs/get_all/', {'limit': 2, 'page_num': 2})
        anon.get('/customers/faqs/get/', {'faq_id': first_customer.faq_id})
        anon.get('/customers/faqs/get/', {'faq_id': first_artist.faq_id})                    # an artist entry: not found
        anon.get('/customers/faqs/get/', {'faq_id': 999999})
        anon.get('/customers/faqs/get/', {'faq_id': 'abc'})
        anon.get('/customers/faqs/get_all/', {'limit': 500})
        anon.get('/customers/faqs/get_all/', {'limit': 50, 'page_num': 9})
        anon.get('/artists/faqs/get_all/')
        anon.get('/artists/faqs/get/', {'faq_id': first_artist.faq_id})
        anon.get('/artists/faqs/get/', {'faq_id': refund.faq_id})                            # a customer entry: not found
        self.assertEqual(len([c for c in recorder.CALLS if c['status'] == 200]), 6)
