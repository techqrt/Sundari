"""Five ways real users break the latest work (payable amount on bookings, portfolio review, the artist page), through the real
endpoints and the real video job; only Razorpay and ffmpeg are faked.

  1. paying from the booking screen   the app sends what it sees (the payable amount) instead of the code
  2. two checkouts open at once       a promo order and a group order for the same booking
  3. walking away and coming back     the 30-minute window, the same code on another booking, both orders paid
  4. racing the video job             the admin reviews, the artist hides or deletes, while a video is still being processed
  5. poking at what is hidden         junk and clever parameters on the endpoints that now hide or add things
"""
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sunndari_apps.artists.models import Portfolio, PromoRedemption
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.booking_address import address_for
from tests.test_customer_promo_lifecycle import LifeCycleBase
from tests.test_video_pipeline import VideoBase

D = Decimal
GET = '/customers/bookings/get/'
GROUP = '/customers/payments/initiate_group/'


class CheckoutBase(LifeCycleBase):

    def screen(self, booking_id=None):
        """What the booking screen shows: (totalAmount, paidAmount, balanceDue, promoCode)."""
        data = self.client.get(GET, {'booking_id': booking_id or self.booking_id}).data['data']
        summary = data['paymentSummary']
        return data['totalAmount'], summary['paidAmount'], summary['balanceDue'], data['promoCode']

    def booking_at(self, start):
        first = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
                'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': start, **address_for(self.client)}
        resp = self.client.post('/customers/bookings/create/', body, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']['booking_id']

    def group(self, *booking_ids):
        resp = self.client.post(GROUP, {'booking_ids': list(booking_ids)}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']

    def initiate_for(self, booking_id, **extra):
        return self.client.post('/customers/payments/initiate/', {'booking_id': booking_id, **extra}, format='json')

    def cash_held(self, booking_id):
        return sum((p.amount for p in Payment.objects.filter(booking_id=booking_id, status__name='paid')), D('0'))


class PayingFromTheBookingScreenTest(CheckoutBase, TestCase):
    """1. The booking now shows ₹1800 to pay. The app must resend the code; this pins down what happens when it does not."""

    def test_sending_the_shown_amount_without_the_code_is_a_part_payment_of_the_full_price(self):
        self.pay()
        shown = self.screen()[2]
        resp = self._initiate(amount=shown)
        self.assertEqual((resp.status_code, resp.data['data']['amount']), (201, 180000), resp.content)
        self.assertEqual(self.screen(), ('2000.00', '0.00', '2000.00', None))          # the screen stops promising the discount
        self.verify(resp.data['data']['gateway_order_id'], 180000)
        self.assertEqual(self.screen(), ('2000.00', '1800.00', '200.00', None))        # never claimed as paid in full
        self.assertEqual(self.uses(), ['released'])

    def test_sending_the_shown_amount_with_the_code_is_refused_and_the_open_order_survives(self):
        data = self.pay()
        resp = self._initiate(promo_code='SAVE10', amount=self.screen()[2])
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(self.screen(), ('1800.00', '0.00', '1800.00', 'SAVE10'))
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)

    def test_resending_only_the_shown_code_pays_exactly_what_the_screen_said(self):
        self.pay()
        total, _, _, code = self.screen()
        again = self._initiate(promo_code=code).data['data']
        self.assertEqual(D(again['amount']) / 100, D(total))
        self.verify(again['gateway_order_id'], again['amount'])
        self.assertEqual(self.screen(), ('1800.00', '1800.00', '0.00', 'SAVE10'))


class TwoCheckoutsOpenTest(CheckoutBase, TestCase):
    """2. A promo order is open, then the customer pays the same booking in a group checkout."""

    def setUp(self):
        super().setUp()
        self.gateway.payment.refund.return_value = {'id': 'rfnd', 'status': 'processed'}
        self.promo_order = self.pay()
        self.other = self.booking_at('12:00:00')

    def test_starting_a_group_checkout_frees_the_code_at_once(self):
        group = self.group(self.booking_id, self.other)
        self.assertEqual(self.uses(), ['released'])
        self.webhook(group['gateway_order_id'], group['amount'], payment_id='pay_g')
        third = self.booking_at('15:00:00')
        resp = self.initiate_for(third, promo_code='SAVE10')
        self.assertEqual(resp.status_code, 201, resp.content)                          # not "already used" for 30 minutes

    def test_a_refused_group_checkout_leaves_the_open_promo_order_alone(self):
        resp = self.client.post(GROUP, {'booking_ids': [self.booking_id, 999999]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.uses(), ['reserved'])
        self.assertEqual(self.screen()[3], 'SAVE10')

    def test_paying_both_orders_keeps_each_booking_paid_exactly_once_group_first(self):
        group = self.group(self.booking_id, self.other)
        self.webhook(group['gateway_order_id'], group['amount'], payment_id='pay_g')
        self.verify(self.promo_order['gateway_order_id'], self.promo_order['amount'], payment_id='pay_late')
        self.assertEqual((self.cash_held(self.booking_id), self.cash_held(self.other)), (D('2000.00'), D('2000.00')))
        self.assertEqual(self.screen(), ('2000.00', '2000.00', '0.00', None))
        self.assertEqual([c.args[1]['amount'] for c in self.gateway.payment.refund.call_args_list], [180000])
        self.assertEqual(self.uses(), ['released'])

    def test_paying_both_orders_keeps_each_booking_paid_exactly_once_promo_first(self):
        group = self.group(self.booking_id, self.other)
        self.verify(self.promo_order['gateway_order_id'], self.promo_order['amount'], payment_id='pay_p')
        self.webhook(group['gateway_order_id'], group['amount'], payment_id='pay_g')
        self.assertEqual((self.cash_held(self.booking_id), self.cash_held(self.other)), (D('1800.00'), D('2000.00')))
        self.assertEqual(self.screen(), ('1800.00', '1800.00', '0.00', 'SAVE10'))
        self.assertEqual(self.screen(self.other), ('2000.00', '2000.00', '0.00', None))
        self.assertEqual([c.args[1]['amount'] for c in self.gateway.payment.refund.call_args_list], [200000])
        self.assertEqual(self.uses(), ['redeemed'])


class WalkingAwayTest(CheckoutBase, TestCase):
    """3. Start with a code, leave, use the code elsewhere, then pay both."""

    def test_both_screens_stay_truthful_and_only_one_discount_is_ever_given(self):
        self.gateway.payment.refund.return_value = {'id': 'rfnd', 'status': 'processed'}
        first = self.pay()
        self.age(first['payment_id'])
        self.assertEqual(self.screen(), ('2000.00', '0.00', '2000.00', None))
        other = self.booking_at('12:00:00')
        second = self.initiate_for(other, promo_code='SAVE10').data['data']
        self.assertEqual(self.screen(other), ('1800.00', '0.00', '1800.00', 'SAVE10'))
        self.verify(first['gateway_order_id'], first['amount'], payment_id='pay_old')     # the old order is paid after all
        self.assertEqual(self.screen(), ('1800.00', '1800.00', '0.00', 'SAVE10'))
        self.assertEqual(self.screen(other), ('2000.00', '0.00', '2000.00', None))        # booking two no longer promises it
        self.verify(second['gateway_order_id'], second['amount'], payment_id='pay_two')   # and its order is paid too
        self.assertEqual(self.screen(other), ('2000.00', '0.00', '2000.00', None))
        self.assertEqual(self.cash_held(other), D('0'))
        self.assertEqual([c.args[1]['amount'] for c in self.gateway.payment.refund.call_args_list], [180000])
        self.assertEqual(sorted(self.uses()), ['redeemed', 'released'])


class RacingTheVideoJobTest(VideoBase):
    """4. Things that happen to a video while the job is still working on it must survive the job finishing."""

    def setUp(self):
        super().setUp()
        for name in ('pending', 'approved', 'rejected'):
            ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name})

    def process_while(self, item, meanwhile):
        def transcode(source, extension, workdir):
            meanwhile()
            return self.fake_result(workdir)
        return self.run_task(item, transcode=transcode)

    def status(self, name):
        return ApprovalStatus.objects.get(name=name).pk

    def test_an_admin_decision_made_during_processing_is_kept(self):
        for decision in ('rejected', 'approved'):
            with self.subTest(decision=decision):
                item = self.pending_item()
                self.assertEqual(self.process_while(item, lambda: Portfolio.set_approval(item.pk, self.status(decision))), 'ready')
                item.refresh_from_db()
                self.assertEqual((item.approval_status.name, item.processing_status), (decision, 'ready'))

    def test_what_the_artist_changes_during_processing_is_kept(self):
        item = self.pending_item()
        self.process_while(item, lambda: self.client_.put('/artists/portfolio/update/',
                           {'portfolio_id': item.pk, 'is_active': False, 'caption': 'do not show'}, format='json'))
        item.refresh_from_db()
        self.assertEqual((item.is_active, item.caption, item.processing_status), (False, 'do not show', 'ready'))
        self.assertTrue(item.file and item.poster and item.duration_seconds)
        self.assertFalse(item.original_file)

    def test_a_video_deleted_during_processing_stays_deleted(self):
        item = self.pending_item()
        outcome = self.process_while(item, lambda: self.client_.delete(f'/artists/portfolio/delete/?portfolio_id={item.pk}'))
        self.assertEqual(outcome, 'deleted')
        self.assertFalse(Portfolio.objects.filter(pk=item.pk).exists())

    def test_the_admin_cannot_approve_a_video_that_cannot_be_watched_yet_but_may_reject_it(self):
        waiting, done = self.pending_item(), self.pending_item()
        self.run_task(done)
        self.client.force_login(get_user_model().objects.create_superuser(username='race', email='r@example.com', password='x'))
        url = reverse('admin:artists_portfolio_changelist')
        page = self.client.post(url, {'action': 'approve_selected', '_selected_action': [waiting.pk, done.pk]}, follow=True)
        waiting.refresh_from_db(); done.refresh_from_db()
        self.assertEqual((waiting.approval_status.name, done.approval_status.name), ('pending', 'approved'))
        self.assertContains(page, '1 not ready to be viewed yet, not approved.')
        self.client.post(url, {'action': 'reject_selected', '_selected_action': [waiting.pk]}, follow=True)
        waiting.refresh_from_db()
        self.assertEqual(waiting.approval_status.name, 'rejected')
