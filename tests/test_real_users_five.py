"""How real users break the five-change round when the features meet each other: visit travel fee + group promo + payment, package
price input, and the pushes. One class per way; each test states what the user did and what must still be true."""
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import TestCase

from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment, PaymentOrder
from tests.test_visit_travel_fee import CANCEL, INITIATE_GROUP, VisitFixture

D = Decimal
VERIFY = '/customers/payments/verify/'


class GroupFixture(VisitFixture):
    """The three-service visit (₹1,200 + ₹1,500 + ₹2,000, travel counted once) with a mocked gateway."""

    def setUp(self):
        super().setUp()
        self.gateway = MagicMock()
        self.counter = 0

        def new_order(data):
            self.counter += 1
            return {'id': f'order_{self.counter}', 'amount': data['amount'], 'currency': 'INR', 'status': 'created'}
        self.gateway.order.create.side_effect = new_order
        self.gateway.utility.verify_payment_signature.return_value = None
        for path in ('initiate_group_payment', 'initiate_payment', 'verify_payment'):
            try:
                patcher = patch(f'sunndari_apps.payments.views.{path}.RazorpayGateway.get_client', return_value=self.gateway)
                patcher.start()
                self.addCleanup(patcher.stop)
            except (ImportError, AttributeError):
                pass
        PromoCode.objects.create(code='SAVE10', discount_percent=10, audience='customer')

    def start(self, ids, code=None):
        body = {'booking_ids': ids, **({'promo_code': code} if code else {})}
        return self.customer.post(INITIATE_GROUP, body, format='json')

    def pay(self, resp):
        order_id, paise = resp.data['data']['gateway_order_id'], resp.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': 'pay_ok', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0,
                                                 'currency': 'INR', 'status': 'paid'}
        return self.customer.post(VERIFY, {'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_ok', 'razorpay_signature': 's'}, format='json')

    def settled(self, booking_id):
        return Payment.total_settled_for_booking(booking_id)

    def total(self, booking_id):
        return Booking.objects.get(booking_id=booking_id).total_amount


class Way1CancelTheFeeCarrierWhileACodedCheckoutIsOpenTest(GroupFixture):
    """The customer starts a coded group checkout, then cancels the booking carrying the travel fee before paying. The fee moves to a
    sibling whose payment was already priced without it."""

    def run_case(self, code):
        ids, _ = self.visit_of_three()
        resp = self.start(ids, code)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.cancel(ids[0])
        self.assertEqual([self.total(i) for i in ids[1:]], [D('1500.00'), D('2000.00')], code)   # nothing was raised under the open checkout
        self.assertEqual(self.pay(resp).status_code, 200)
        for booking_id in ids[1:]:
            self.assertGreaterEqual(self.settled(booking_id), self.total(booking_id), f'{code}: booking {booking_id} underpaid')

    def test_the_fee_does_not_move_under_an_open_plain_checkout_so_nothing_is_underpaid(self):
        self.run_case(None)

    def test_the_fee_does_not_move_under_an_open_coded_checkout_so_nothing_is_underpaid(self):
        self.run_case('SAVE10')

    def test_with_no_checkout_open_the_fee_still_moves_to_the_next_unpaid_booking(self):
        ids, _ = self.visit_of_three()
        self.cancel(ids[0])
        self.assertEqual(self.total(ids[1]), D('1700.00'))

    def test_a_checkout_started_after_the_fee_moved_asks_for_the_new_total(self):
        ids, _ = self.visit_of_three()
        self.cancel(ids[0])
        resp = self.start(ids[1:])
        self.assertEqual(resp.data['data']['amount'], 370000)                      # 1,700 + 2,000


class Way2CancelOneBookingOfAnUnpaidCodedGroupThenPayTest(GroupFixture):

    def test_paying_the_whole_order_after_one_booking_was_cancelled_does_not_keep_the_cancelled_ones_money(self):
        ids, _ = self.visit_of_three()
        resp = self.start(ids, 'SAVE10')
        self.cancel(ids[2])
        pay = self.pay(resp)
        self.assertEqual(pay.status_code, 200, pay.data)
        self.assertEqual([p.status.name for p in Payment.objects.filter(booking_id=ids[2])], ['refunded'])     # the cancelled one gets its money back
        self.assertEqual([self.settled(i) for i in ids[:2]], [D('1200.00'), D('1500.00')])                    # the others are fully settled
        live = PromoRedemption.objects.filter(status__in=['reserved', 'redeemed'])
        self.assertEqual({(r.payment.booking_id, r.status) for r in live}, {(ids[0], 'redeemed'), (ids[1], 'redeemed')})


class Way3JunkPackagePricesTest(VisitFixture):

    def test_junk_and_tiny_prices_are_refused_on_create_and_update_and_never_stored(self):
        package = self.packages[0]
        for junk in (0, '0', 0.99, '0.99', -5, 'NaN', 'Infinity', '-Infinity', '1e999', 'abc', '', None, [], {}, '₹500', '1,000', '0.001'):
            before = package.__class__.objects.get(pk=package.pk).price
            resp = self.artist_client.put('/artists/packages/update/', {'package_id': package.package_id, 'price': junk}, format='json')
            self.assertEqual(resp.status_code, 400, (junk, resp.status_code))
            self.assertEqual(package.__class__.objects.get(pk=package.pk).price, before, junk)

    def test_exactly_one_rupee_and_the_decimals_are_accepted(self):
        package = self.packages[0]
        for good, expected in (('1', '1.00'), (1, '1.00'), ('1.00', '1.00'), ('499.99', '499.99'), (500, '500.00')):
            resp = self.artist_client.put('/artists/packages/update/', {'package_id': package.package_id, 'price': good}, format='json')
            self.assertEqual(resp.status_code, 200, (good, resp.data))
            self.assertEqual(str(package.__class__.objects.get(pk=package.pk).price), expected)


class Way4ARupeePackageMeetsAPromoTest(GroupFixture):

    def test_a_one_rupee_service_in_a_coded_group_never_creates_a_payment_below_the_gateway_minimum(self):
        self.packages[1].__class__.objects.filter(pk=self.packages[1].pk).update(price=1)
        ids, _ = self.visit_of_three()
        resp = self.start(ids, 'SAVE10')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['data']['amount'], 288090)                                  # (1,200 + 1 + 2,000) less 10%, in paise
        self.assertTrue(all(p.amount >= D('0.01') for p in Payment.objects.filter(booking_id__in=ids)))
        self.assertEqual(self.pay(resp).status_code, 200)
        self.assertEqual([self.settled(i) for i in ids], [self.total(i) for i in ids])


class Way5RepeatedCreateAndCheckoutTapsTest(GroupFixture):

    def test_hammering_create_and_group_checkout_leaves_one_fee_one_order_and_one_use(self):
        first = self.book(0, '09:00:00')
        reference = first.data['data']['visit_group']
        for _ in range(3):
            self.book(1, '12:00:00', visit_group=reference)
            self.book(2, '15:00:00', visit_group=reference)
        ids = list(Booking.objects.filter(visit_group=reference).order_by('booking_id').values_list('booking_id', flat=True))
        self.assertEqual(len(ids), 3)
        self.assertEqual(sum(self.total(i) for i in ids), D('4700.00'))
        responses = [self.start(ids, 'SAVE10') for _ in range(4)]
        self.assertEqual({r.status_code for r in responses}, {201})
        self.assertEqual({r.data['data']['amount'] for r in responses}, {423000})
        self.assertEqual(PromoRedemption.objects.filter(status__in=['reserved', 'redeemed']).count(), 3)
        self.assertEqual(PaymentOrder.objects.filter(promo_redemptions__status='reserved').distinct().count(), 1)
        self.assertEqual(self.pay(responses[-1]).status_code, 200)
        self.assertEqual([self.settled(i) for i in ids], [self.total(i) for i in ids])
