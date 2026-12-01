"""Five ways real users break the customer promo-code feature, each driven through the real endpoints (Razorpay is the only fake).

  1. hostile input      the app (or someone with curl) sends junk as the code, and extra fields that try to set the price
  2. the admin moves    the code is edited, switched off or expires while a customer is already at the payment screen
  3. cheating the pay   the customer claims a payment the gateway did not take, or someone else's order
  4. cancelling twice   a replayed or late cancel tries to recycle the code, free a use that belongs to another booking, or cancel a finished job
  5. people leave       the artist or the customer is gone by the time the money arrives
"""
from decimal import Decimal
from unittest.mock import MagicMock

from django.test import TestCase

from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.payments.models import Payment
from tests.test_customer_promo_lifecycle import LifeCycleBase
from tests.test_customers import make_customer

D = Decimal
VALIDATE = '/customers/promo/validate/'
INITIATE = '/customers/payments/initiate/'


class HostileInputTest(LifeCycleBase, TestCase):
    """1. Anything can arrive in `promo_code`: it must be refused (400), never crash (500), and never leave a use behind."""

    JUNK = [123, 1.5, True, ['SAVE10'], {'code': 'SAVE10'}, 'X' * 10000, "SAVE10' OR '1'='1", 'SAVE10; DROP TABLE payments;--',
            '😀', 'SAVE10\x00', '%', 'SAVE10 SAVE10', '‮SAVE10']

    def test_junk_in_the_code_is_refused_on_both_endpoints_and_records_nothing(self):
        for junk in self.JUNK:
            with self.subTest(junk=repr(junk)[:30], endpoint='validate'):
                resp = self.client.post(VALIDATE, {'booking_id': self.booking_id, 'promo_code': junk}, format='json')
                self.assertEqual(resp.status_code, 400, resp.content)
            with self.subTest(junk=repr(junk)[:30], endpoint='initiate'):
                resp = self._initiate(promo_code=junk)
                self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual((PromoRedemption.objects.count(), Payment.objects.count()), (0, 0))

    def test_junk_in_the_other_fields_is_refused_not_a_crash(self):
        for body in ({'booking_id': 'abc', 'promo_code': 'SAVE10'}, {'booking_id': None, 'promo_code': 'SAVE10'},
                     {'booking_id': -1, 'promo_code': 'SAVE10'}, {'booking_id': 10 ** 30, 'promo_code': 'SAVE10'},
                     {'booking_id': [self.booking_id], 'promo_code': 'SAVE10'}, {'promo_code': 'SAVE10'}, {}):
            for url in (VALIDATE, INITIATE):
                with self.subTest(body=body, url=url):
                    resp = self.client.post(url, body, format='json')
                    self.assertIn(resp.status_code, (400, 404), resp.content)
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_a_client_cannot_set_the_price_by_sending_extra_fields(self):
        resp = self._initiate(promo_code='SAVE10', discount_amount='1999.00', payable_amount='1.00', discount_percent=99,
                              total_amount=1, payment_type='full', audience='artist')
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual((data['amount'], data['discount_amount'], data['payable_amount']), (180000, '200.00', '1800.00'))
        self.assertEqual(PromoRedemption.objects.get().discount_amount, D('200.00'))

    def test_a_client_cannot_name_its_own_part_amount_with_a_code(self):
        for extra in ({'amount': 1}, {'amount': '1.00'}, {'payment_type': 'advance'}):
            with self.subTest(extra=extra):
                self.assertEqual(self._initiate(promo_code='SAVE10', **extra).status_code, 400)
        self.assertEqual((PromoRedemption.objects.count(), Payment.objects.count()), (0, 0))

    def test_the_code_works_the_same_in_any_case_and_with_spaces_but_not_with_look_alike_letters(self):
        self.assertEqual(self.client.post(VALIDATE, {'booking_id': self.booking_id, 'promo_code': '\tsave10\n'}, format='json').status_code, 200)
        self.assertEqual(self.client.post(VALIDATE, {'booking_id': self.booking_id, 'promo_code': 'SАVE10'}, format='json').status_code, 400)   # Cyrillic А


class AdminChangesMidFlightTest(LifeCycleBase, TestCase):
    """2. The customer holds a discounted order; the admin edits, switches off or expires the code before it is paid."""

    def _paid_after(self, **change):
        data = self.pay()
        PromoCode.objects.filter(pk=self.promo.pk).update(**change)
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        return data

    def test_a_customer_who_already_holds_an_order_still_gets_the_discount_they_were_quoted_after_the_percent_changes(self):
        self._paid_after(discount_percent=50)
        use = PromoRedemption.objects.get()
        self.assertEqual((use.status, use.discount_amount), ('redeemed', D('200.00')))          # the quote is a snapshot, not recomputed
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))

    def test_a_code_switched_off_or_expired_after_the_order_was_made_still_settles_that_order(self):
        from django.utils import timezone
        from datetime import timedelta
        self._paid_after(is_active=False, valid_until=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.uses(), ['redeemed'])
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), D('2000.00'))

    def test_the_switched_off_code_is_refused_for_everyone_who_has_not_started(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=False)
        self.assertEqual(self._initiate(promo_code='SAVE10').status_code, 400)
        self.assertEqual(self.client.get('/customers/promo/get_all/').data['data']['data'], [])

    def test_tapping_pay_again_after_the_code_is_switched_off_gives_back_the_same_open_order(self):
        data = self.pay()
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=False)
        again = self._initiate(promo_code='SAVE10')
        self.assertEqual((again.status_code, again.data['data']['payment_id']), (200, data['payment_id']))   # the quote already given is honoured
        self.assertEqual(self.uses(), ['reserved'])
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.uses(), ['redeemed'])

    def test_deleting_a_code_that_has_uses_is_blocked(self):
        from django.db.models import ProtectedError
        self.pay()
        with self.assertRaises(ProtectedError):
            self.promo.delete()


class CheatingThePaymentTest(LifeCycleBase, TestCase):
    """3. The customer says 'paid' when the gateway took less, or uses someone else's order."""

    def test_a_gateway_that_took_less_than_the_discounted_amount_does_not_settle_the_booking(self):
        data = self.pay()
        self._gateway_says_paid(data['gateway_order_id'], data['amount'], amount_paid=100)
        resp = self._verify(data['gateway_order_id'])
        self.assertNotEqual(resp.status_code, 200, resp.content)
        self.assertEqual((self.uses(), Payment.total_settled_for_booking(self.booking_id)), (['released'], 0))
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'pending')

    def test_a_gateway_order_for_a_different_amount_does_not_settle_the_booking(self):
        data = self.pay()
        self._gateway_says_paid(data['gateway_order_id'], 100)                                   # an order for ₹1 presented as the ₹1800 one
        resp = self._verify(data['gateway_order_id'])
        self.assertNotEqual(resp.status_code, 200, resp.content)
        self.assertNotEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'paid')
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_another_customer_cannot_verify_someone_elses_promo_order(self):
        data = self.pay()
        other, _ = make_customer(phone_number='+919200000071')
        self._gateway_says_paid(data['gateway_order_id'], data['amount'])
        resp = self._verify(data['gateway_order_id'], client=other)
        self.assertNotEqual(resp.status_code, 200, resp.content)
        self.assertEqual((self.uses(), Payment.total_settled_for_booking(self.booking_id)), (['reserved'], 0))

    def test_another_customer_cannot_cancel_or_pay_the_booking_to_free_the_use(self):
        self.pay()
        other, _ = make_customer(phone_number='+919200000072')
        self.assertNotEqual(other.put('/customers/bookings/cancel/', {'booking_id': self.booking_id}, format='json').status_code, 200)
        self.assertEqual(other.post(INITIATE, {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json').status_code, 400)
        self.assertEqual(self.uses(), ['reserved'])

    def test_a_forged_webhook_does_not_redeem_the_use(self):
        from rest_framework.test import APIClient
        data = self.pay()
        raw = b'{"event":"payment.captured","payload":{"payment":{"entity":{"id":"pay_x","order_id":"%s","amount":%d,"status":"captured"}}}}' % (
            data['gateway_order_id'].encode(), data['amount'])
        resp = APIClient().generic('POST', '/customers/payments/webhook/razorpay/', raw, content_type='application/json',
                                   HTTP_X_RAZORPAY_SIGNATURE='f' * 64)
        self.assertGreaterEqual(resp.status_code, 400)
        self.assertEqual((self.uses(), Payment.total_settled_for_booking(self.booking_id)), (['reserved'], 0))


class CancelAbuseTest(LifeCycleBase, TestCase):
    """4. A replayed cancel, a cancel after the work is done, or a cancel that races a new use of the code."""

    def _paid(self):
        data = self.pay()
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        return data

    def test_cancelling_twice_refunds_once_and_frees_the_use_once(self):
        data = self._paid()
        self.gateway.payment.refund.return_value = {'id': 'rfnd_1', 'status': 'processed'}
        self.assertEqual(self.cancel().status_code, 200)
        again = self.cancel()
        self.assertNotEqual(again.status_code, 500, again.content)
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual((Payment.objects.get(payment_id=data['payment_id']).status.name, self.uses()), ('refunded', ['released']))

    def test_a_replayed_cancel_of_booking_one_does_not_free_the_use_that_booking_two_took(self):
        self._paid()
        self.gateway.payment.refund.return_value = {'id': 'rfnd_1', 'status': 'processed'}
        self.assertEqual(self.cancel().status_code, 200)
        second = self.second_booking()
        again = self._initiate_for_second(second)
        self.assertEqual(self.uses(), ['released', 'reserved'])
        self.cancel()                                                                           # the replay of booking one's cancel
        self.assertEqual(self.uses(), ['released', 'reserved'])                                 # booking two's use is untouched
        self.assertEqual(Payment.objects.get(payment_id=again['payment_id']).status.name, 'pending')

    def test_refunding_one_booking_never_frees_the_use_another_booking_holds_under_a_different_code(self):
        self.code('BIG', 25)
        data = self._paid()
        second = self.second_booking()
        held = self.client.post(INITIATE, {'booking_id': second, 'promo_code': 'BIG'}, format='json')
        self.assertEqual(held.status_code, 201, held.content)
        self.gateway.payment.refund.return_value = {'id': 'rfnd_1', 'status': 'processed'}
        self.assertEqual(self.cancel().status_code, 200)
        by_code = dict(PromoRedemption.objects.values_list('promo__code', 'status'))
        self.assertEqual(by_code, {'SAVE10': 'released', 'BIG': 'reserved'})
        self.assertEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'refunded')

    def test_the_code_is_never_live_on_two_bookings_at_once_even_through_cancel_and_retry_loops(self):
        second = self.second_booking()
        for _ in range(3):
            self.pay()
            refused = self.client.post(INITIATE, {'booking_id': second, 'promo_code': 'SAVE10'}, format='json')
            self.assertEqual(refused.status_code, 400, refused.content)
            self.assertEqual(self.cancel().status_code, 200)
            self.assertEqual(PromoRedemption.objects.filter(status__in=['reserved', 'redeemed']).count(), 0)
            Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name='pending'))
        self.assertLessEqual(PromoRedemption.objects.filter(status__in=['reserved', 'redeemed']).count(), 1)

    def test_a_finished_job_cannot_be_cancelled_to_get_the_money_and_the_code_back(self):
        data = self._paid()
        Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name='completed'))
        resp = self.cancel()
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual((Payment.objects.get(payment_id=data['payment_id']).status.name, self.uses()), ('paid', ['redeemed']))
        self.gateway.payment.refund.assert_not_called()

    def _initiate_for_second(self, booking_id):
        resp = self.client.post(INITIATE, {'booking_id': booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']


class PeopleLeaveTest(LifeCycleBase, TestCase):
    """5. The artist or the customer is gone by the time the money arrives."""

    def test_the_artist_leaving_after_the_code_was_reserved_refunds_the_capture_and_frees_the_use_for_others(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=1)
        data = self.pay()
        self.profile.user.is_active = False
        self.profile.user.save(update_fields=['is_active'])
        self.gateway.payment.refund.return_value = {'id': 'rfnd_a', 'status': 'processed'}
        self.verify(data['gateway_order_id'], data['amount'])
        payment = Payment.objects.get(payment_id=data['payment_id'])
        self.assertNotEqual(payment.status.name, 'paid', 'the money must not be kept for a booking nobody can accept')
        self.assertEqual(self.uses(), ['released'])
        other = self.another_customer()
        self.assertEqual(PromoCode.find_usable('SAVE10', 'customer', customer_id=other.user_id), self.promo)    # the last use is free again

    def test_the_use_is_freed_even_when_the_gateway_is_down_and_the_refund_has_to_wait(self):
        data = self.pay()
        self.profile.user.is_active = False
        self.profile.user.save(update_fields=['is_active'])
        self.gateway.payment.refund.side_effect = RuntimeError('gateway down')
        self.verify(data['gateway_order_id'], data['amount'])
        payment = Payment.objects.get(payment_id=data['payment_id'])
        self.assertIsNone(payment.gateway_refund_id)                                            # the refund really did not go out
        self.assertEqual(self.uses(), ['released'])                                             # but the customer is not locked out of the code
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_the_customer_leaving_before_the_webhook_arrives_refunds_and_frees_the_use(self):
        data = self.pay()
        self.customer.is_active = False
        self.customer.save(update_fields=['is_active'])
        self.gateway.payment.refund.return_value = {'id': 'rfnd_c', 'status': 'processed'}
        self.assertEqual(self.webhook(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertNotEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'paid')
        self.assertEqual(self.uses(), ['released'])
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)

    def test_a_deactivated_customer_cannot_start_a_promo_payment(self):
        self.customer.is_active = False
        self.customer.save(update_fields=['is_active'])
        resp = self._initiate(promo_code='SAVE10')
        self.assertGreaterEqual(resp.status_code, 400)
        self.assertEqual(PromoRedemption.objects.count(), 0)
