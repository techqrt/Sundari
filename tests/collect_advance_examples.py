"""Records the real request and response of the advance-payment calls into docs/tools/advance_examples.json, which
build_advance_guide.py turns into the "partial payment" frontend guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_advance_examples
"""
import json
import os

from rest_framework.test import APIClient

from tests import collect_round_examples as recorder
from tests.booking_proof import upload_proof
from tests.test_balance_confirmation import BalanceBase

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'advance_examples.json')


class CollectAdvanceExamples(BalanceBase):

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
        super().tearDownClass()

    def init(self, booking_id, **body):
        return self.customer_client.post('/customers/payments/initiate/', {'booking_id': booking_id, **body}, format='json')

    def test_collect(self):
        # 1. A normal (full) booking, exactly as before, and an advance booking.
        full_id = self.make_booking('full', hour=9)
        advance_id = self.make_booking('advance', hour=11)
        self.customer_client.get('/customers/bookings/get/', {'booking_id': advance_id})
        # 2. Paying the advance: the amount is fixed by the server.
        self.init(advance_id, amount='1500.00')                                   # refused: a different amount
        self.pay(advance_id)                                                      # initiate (no amount) + verify
        self.customer_client.get('/customers/bookings/get/', {'booking_id': advance_id})
        self.init(advance_id)                                                     # refused: the advance is already paid
        self.init(advance_id, payment_type='balance')                             # opens an order for the rest
        # 3. A group checkout with an advance booking in it is refused.
        self.customer_client.post('/customers/payments/initiate_group/', {'booking_ids': [full_id, advance_id]}, format='json')
        # 4. The artist side: the service runs on the advance only; the rest is answered at the end.
        in_progress = self.in_progress('advance', hour=12)
        self.confirm(self.make_booking('full', hour=13), True)                    # refused: nothing to confirm on a full booking
        self.artist_client.get('/artists/bookings/get/', {'booking_id': in_progress})
        upload_proof(self.artist_client, in_progress)
        self.put('/artists/bookings/completion_pin/request/', in_progress)        # refused: not answered yet
        self.confirm(in_progress, False)                                          # No
        self.confirm(in_progress, False)                                          # the same answer again
        self.artist_client.get('/artists/bookings/get_all/', {'page_num': 1, 'limit': 5})
        self.confirm(in_progress, True)                                           # No can become Yes
        self.confirm(in_progress, False)                                          # a Yes is final
        self.complete(in_progress)                                                # the photo is already there
        self.customer_client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5})
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, 'w', encoding='utf-8') as handle:
            json.dump(recorder.CALLS, handle, indent=1, ensure_ascii=False, default=str)
        print(f'RECORDED {len(recorder.CALLS)} calls -> {OUT}')
        for c in recorder.CALLS:
            print(c['method'], c['path'], c['status'])
