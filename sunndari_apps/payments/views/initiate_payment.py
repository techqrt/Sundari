import razorpay
from datetime import timedelta
from django.db.models import F, Sum
from django.utils import timezone
from django.db import IntegrityError, OperationalError, transaction
from rest_framework import status
from rest_framework.response import Response

from sunndari.config import Configurations
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.booking_alerts import notify_artist_booking_paid
from sunndari_apps.customers.advance_payment import initiate_terms
from sunndari_apps.customers.promo import BookingPromo
from sunndari_apps.artists.models.promo_code import PromoCode, PromoRedemption
from sunndari_apps.payments.models import Payment
from sunndari_apps.payments.gateway import RazorpayGateway
from sunndari_apps.payments.dataclasses.request.create.initiate_payment import InitiatePaymentRequest
from sunndari_apps.wallet.models.redemption_tier import RedemptionTier
from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
from sunndari_apps.wallet.models.coin_transaction import CoinTransaction
from sunndari.constants import Constants


# How long a payment may wait for its gateway order before it is treated as one that never got it.
ORDER_CREATION_GRACE = timedelta(minutes=2)


class InitiatePaymentView:

    @staticmethod
    def _debit_redemption_or_fail(**debit_kwargs) -> None:
        """Shared by both places this view debits a redemption's coins. `debit_kwargs`
        must include `payment_id` (also read here, not just passed through, so a
        failure can be recorded against the same payment). A genuine balance problem
        (ValueError) and a lock-contention problem (OperationalError — e.g. SQLite's
        "database is locked" under concurrent requests against the same wallet, or a
        Postgres lock-timeout/serialization failure) are both real possibilities under
        concurrent redemption attempts; either way the payment is marked failed so it
        isn't left 'pending' with a quoted price nothing backs, but OperationalError is
        surfaced as a clean, retry-friendly message rather than the raw driver error
        Common().exception_handler's generic branch would otherwise produce."""
        payment_id = debit_kwargs['payment_id']
        try:
            CustomerWallet.debit(**debit_kwargs)
        except ValueError as e:
            failed_status = PaymentStatus.objects.filter(name='failed').first()
            Payment.mark_failed(payment_id=payment_id, status_id=failed_status.status_id, failure_reason=str(e)[:300])
            raise
        except OperationalError:
            failed_status = PaymentStatus.objects.filter(name='failed').first()
            Payment.mark_failed(
                payment_id=payment_id, status_id=failed_status.status_id,
                failure_reason='Wallet was locked by a concurrent request.',
            )
            raise ValueError(Constants.wallet_busy_please_retry)

    @staticmethod
    def _commission_split(booking_id: int, artist_id: int, amount):
        """(commission, artist payout) for `amount`, at the rate snapshotted on the booking when it was created (so a later
        change to the artist's rate doesn't alter what was quoted); bookings that pre-date it fall back to the artist's
        current rate."""
        artist = ArtistProfile.objects.filter(artist_id=artist_id).first()
        booking_rate = Booking.objects.filter(booking_id=booking_id).values_list('commission_rate', flat=True).first()
        commission_rate = booking_rate if booking_rate is not None else artist.commission_rate
        commission_amount = round(amount * commission_rate / 100, 2)
        return commission_amount, amount - commission_amount

    @staticmethod
    def _release_promo_attempt(payment_id: int, reason: str) -> None:
        """Gives up on a pending payment that took no money: marks it failed and frees its promo use, so the code can be
        used again. A capture that still arrives for it later is settled by the normal settlement rules."""
        failed_status = PaymentStatus.objects.filter(name='failed').first()
        Payment.mark_failed(payment_id=payment_id, status_id=failed_status.status_id, failure_reason=reason[:300])
        PromoRedemption.objects.filter(payment_id=payment_id, status='reserved').update(
            status='released', updated_at=timezone.now(),
        )

    @staticmethod
    def _void_superseded_attempts(booking_id: int, amount, payment_type: str, with_coins: bool) -> None:
        """A new attempt replaces earlier ones that can no longer be completed, so they neither block it nor keep the customer's coins.
          - An attempt that spent coins and was abandoned (older than the pending window, which is when it stops blocking anything) is
            marked failed and its coins are given back. Its cash may still arrive late: settlement refunds that (COINS_RETURNED), so the
            customer never ends up with the coins and the value both.
          - When the new attempt uses coins, the customer's own earlier cash-only attempt for the same amount is marked failed: it took
            no money and would otherwise block the coin payment for the whole pending window. If its cash does arrive, the usual
            overpayment rule applies.
        An attempt still being created, a group order and a promo attempt are left alone."""
        window_start = timezone.now() - timedelta(minutes=Configurations.payment_pending_window_minutes)
        with transaction.atomic():
            Booking.objects.select_for_update().get(booking_id=booking_id)
            for payment in Payment.objects.select_for_update().filter(booking_id=booking_id, status__name='pending', order__isnull=True):
                if (payment.gateway_order_id or '').startswith('PENDING-') and payment.created_at >= timezone.now() - ORDER_CREATION_GRACE:
                    continue
                redemption_ids = list(CoinTransaction.objects.filter(
                    payment_id=payment.payment_id, transaction_type='REDEMPTION', reversals__isnull=True,
                ).values_list('transaction_id', flat=True))
                if redemption_ids:
                    if payment.created_at >= window_start:
                        continue                                  # still open: the pending-window rule below answers it
                    reason = 'Replaced by a newer attempt; its coins were returned'
                elif with_coins and payment.amount == amount and payment.payment_type == payment_type:
                    reason = 'Replaced by a payment with coins'
                else:
                    continue
                InitiatePaymentView._release_promo_attempt(payment.payment_id, reason)
                for transaction_id in redemption_ids:
                    CustomerWallet.reverse_redemption(redemption_transaction_id=transaction_id)

    def _release_open_promo_attempts(self, booking_id: int) -> None:
        """The customer is paying without a promo code now: any earlier attempt on this booking that was holding a code is
        replaced, so its amount cannot block this payment and the code is not left reserved."""
        for payment_id in list(Payment.objects.filter(
            booking_id=booking_id, status__name='pending', promo_redemption__status='reserved',
        ).values_list('payment_id', flat=True)):
            self._release_promo_attempt(payment_id, 'Replaced by a payment without a promo code')

    @staticmethod
    def _promo_fields(payment_amount, discount_amount, promo_code: str, covered: bool = False) -> dict:
        return {
            'promo_code': promo_code, 'discount_amount': f'{discount_amount:.2f}',
            'payable_amount': f'{payment_amount:.2f}', 'fully_covered_by_promo': covered,
        }

    def _initiate_with_promo(self, params: InitiatePaymentRequest, booking: dict, promo_code: str, requested_amount, payment_type: str):
        """Starts a payment for the WHOLE booking with a promo code. Everything is worked out and checked again here, on the
        server and under a lock, whatever an earlier validate call said: the discount is the code's percent of the booking's
        total, the cash charged is the rest, and the code is reserved for this payment (it is counted as used only when the
        payment is paid). The artist's commission and payout stay on the full price: the platform bears the discount."""
        if params.redemption_tier_id is not None:
            raise ValueError(Constants.promo_with_coins)
        if Booking.objects.filter(booking_id=params.booking_id, payment_option='advance').exists():
            raise ValueError(Constants.promo_advance_booking)
        if requested_amount is not None or payment_type != 'full':
            raise ValueError(Constants.promo_whole_booking_only)

        window_start = timezone.now() - timedelta(minutes=Configurations.payment_pending_window_minutes)
        free_completion = False
        with transaction.atomic():
            # The code is written to first, before anything is read: that takes the database's write lock now, so two
            # requests for the last use queue here and the second one sees the first one's use (SQLite has no row locks).
            PromoCode.objects.filter(code=promo_code.upper(), audience='customer').update(is_active=F('is_active'))
            Booking.objects.select_for_update().get(booking_id=params.booking_id)
            # An abandoned attempt (on this or another booking) no longer holds this customer's use of the code.
            PromoRedemption.release_stale_reservations(customer_id=params.user_id)

            pending = list(Payment.objects.select_for_update().filter(booking_id=params.booking_id, status__name='pending'))
            held = {r.payment_id: r for r in PromoRedemption.objects.select_related('promo').filter(
                payment__in=pending, status='reserved')}
            # The same code on an order opened a moment ago (a double tap, a retry): that order is answered again. If that
            # attempt has no gateway order yet it is being created right now by another request: this one waits for it
            # (payment in progress) instead of replacing it, as a payment without a code does. An attempt that never got
            # its order (the request died) is older than the grace period and is replaced like any other.
            for payment in pending:
                redemption = held.get(payment.payment_id)
                if redemption is not None and redemption.promo.code == promo_code.upper() and payment.created_at >= window_start:
                    if (payment.gateway_order_id or '').startswith('PENDING-'):
                        if payment.created_at >= timezone.now() - ORDER_CREATION_GRACE:
                            raise ValueError(Constants.payment_in_progress)
                        continue
                    data = {
                        'payment_id': payment.payment_id, 'gateway_order_id': payment.gateway_order_id,
                        'razorpay_key_id': Configurations.razorpay_key_id, 'amount': int(round(payment.amount * 100)),
                        'currency': Configurations.razorpay_currency,
                        **self._promo_fields(payment.amount, redemption.discount_amount, redemption.promo.code),
                    }
                    return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(
                        message='A payment order with this promo code is already open; reusing it.', data=data))

            quote = BookingPromo.quote(params.booking_id, params.user_id, promo_code)

            # Any other open attempt on this booking is replaced, unless it spent coins (those are only undone when the
            # booking is cancelled, so it stays and this payment is refused as one already in progress).
            if CoinTransaction.objects.filter(
                transaction_type='REDEMPTION', payment__in=pending, reversals__isnull=True,
            ).exists():
                raise ValueError(Constants.payment_in_progress)
            for payment in pending:
                self._release_promo_attempt(payment.payment_id, 'Replaced by a new payment attempt with a promo code')

            total, discount, charge_amount = quote['total'], quote['discount'], quote['payable']
            commission_amount, artist_payout_amount = self._commission_split(params.booking_id, booking['artist_id'], total)
            pending_status = PaymentStatus.objects.filter(name='pending').first()
            payment_id = Payment().create(
                booking_id=params.booking_id, customer_id=params.user_id, artist_id=booking['artist_id'],
                amount=charge_amount, commission_amount=commission_amount, artist_payout_amount=artist_payout_amount,
                status_id=pending_status.status_id, payment_type='full',
            )
            try:
                with transaction.atomic():
                    PromoRedemption.objects.create(
                        promo=quote['promo'], customer_id=params.user_id, payment_id=payment_id, discount_amount=discount)
            except IntegrityError:
                raise ValueError(Constants.promo_already_used)      # a simultaneous request took this customer's use

            if charge_amount == 0:
                # The code covers the whole booking: nothing to charge and no gateway order (the gateway refuses a zero
                # order). The payment is settled on the spot and the use is final.
                paid_status = PaymentStatus.objects.filter(name='paid').first()
                Payment.mark_paid_via_promo(payment_id=payment_id, status_id=paid_status.status_id)
                PromoRedemption.objects.filter(payment_id=payment_id).update(status='redeemed', updated_at=timezone.now())
                free_completion = True

        promo_code_text = quote['promo'].code
        if free_completion:
            notify_artist_booking_paid(params.booking_id)
            return Response(
                status=status.HTTP_201_CREATED,
                data=Utils.success_response_data(
                    message='Payment fully covered by the promo code — no payment gateway action needed.',
                    data={'payment_id': payment_id, 'amount': 0, 'currency': Configurations.razorpay_currency,
                          **self._promo_fields(charge_amount, discount, promo_code_text, covered=True)},
                )
            )

        # The gateway is called after the rows are committed, never inside the transaction. Razorpay amounts are in paise,
        # always derived from the server's own charge_amount, never a figure the app sent.
        amount_in_paise = int(round(charge_amount * 100))
        try:
            razorpay_order = RazorpayGateway.get_client().order.create(data={
                'amount': amount_in_paise,
                'currency': Configurations.razorpay_currency,
                'receipt': f'payment_{payment_id}',
            })
        except (razorpay.errors.BadRequestError, razorpay.errors.ServerError, razorpay.errors.GatewayError) as e:
            self._release_promo_attempt(payment_id, str(e))
            raise ValueError('Unable to initiate payment with the payment gateway. Please try again.')
        Payment.set_gateway_order(payment_id=payment_id, gateway='razorpay', gateway_order_id=razorpay_order['id'])
        return Response(
            status=status.HTTP_201_CREATED,
            data=Utils.success_response_data(
                message='Payment initiated. Complete payment using the returned order reference.',
                data={
                    'payment_id': payment_id, 'gateway_order_id': razorpay_order['id'],
                    'razorpay_key_id': Configurations.razorpay_key_id, 'amount': amount_in_paise,
                    'currency': Configurations.razorpay_currency,
                    **self._promo_fields(charge_amount, discount, promo_code_text),
                },
            )
        )

    @Common().exception_handler
    def initiate_extract(self, params: InitiatePaymentRequest):
        booking = Booking.get(booking_id=params.booking_id)
        if not booking or booking['customer_id'] != params.user_id:
            raise ValueError(Constants.booking_not_found)

        status_name = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if status_name not in Booking.ACTIVE_STATUSES:
            raise ValueError(f"Payment cannot be initiated — booking is '{status_name}'.")
        # An unpaid booking does not hold its slot, so check it is still free before taking money.
        if status_name == 'pending' and Booking.slot_taken_by_other(params.booking_id):
            raise ValueError(Constants.payment_slot_taken_before_pay)
        # Do not take money for a request the artist cannot accept (switched off, locked, not approved or unpaid):
        # it could only sit unaccepted until the booking date passes. The customer can cancel it instead. A payment
        # already in progress when the artist went off is still settled, and refunded if nobody acts.
        if status_name == 'pending' and ArtistProfile.accept_block_reason(booking['artist_id']):
            raise ValueError(Constants.payment_artist_cannot_accept)

        # Counts cash paid PLUS any coin-redeemed value already settled on a prior
        # successful payment for this booking (e.g. an earlier advance payment that
        # used redemption) — total_paid_for_booking() alone would understate this.
        already_settled = Payment.total_settled_for_booking(booking_id=params.booking_id)
        remaining_due = booking['total_amount'] - already_settled
        if remaining_due <= 0:
            raise ValueError(Constants.payment_already_completed)

        # An advance booking is asked for what the server says (the app may not name another figure); every other
        # booking keeps exactly the behaviour it always had.
        requested_amount, payment_type = initiate_terms(
            booking_id=params.booking_id, already_settled=already_settled,
            requested_amount=params.amount, requested_type=params.payment_type,
        )
        amount = requested_amount if requested_amount is not None else remaining_due
        if amount <= 0 or amount > remaining_due:
            raise ValueError(Constants.invalid_payment_amount)

        promo_code = (params.promo_code or '').strip()
        if promo_code:
            return self._initiate_with_promo(params, booking, promo_code, requested_amount, payment_type)
        self._release_open_promo_attempts(params.booking_id)
        self._void_superseded_attempts(params.booking_id, amount, payment_type, with_coins=params.redemption_tier_id is not None)

        # Orders for this booking that were started recently and not yet paid or failed. A
        # double-tap or a retry must not create a second order for the same money: the same
        # amount is answered with the existing order, and anything that would commit more than
        # the booking's remaining due is refused (otherwise two verified orders overpay it).
        live_pending = Payment.objects.filter(
            booking_id=params.booking_id, status__name='pending',
            created_at__gte=timezone.now() - timedelta(minutes=Configurations.payment_pending_window_minutes),
        )
        if params.redemption_tier_id is None:
            existing = live_pending.filter(order__isnull=True, amount=amount).exclude(
                gateway_order_id__startswith='PENDING-',
            ).order_by('-payment_id').first()
            if existing:
                return Response(
                    status=status.HTTP_200_OK,
                    data=Utils.success_response_data(
                        message='A payment order for this amount is already open; reusing it.',
                        data={
                            'payment_id': existing.payment_id,
                            'gateway_order_id': existing.gateway_order_id,
                            'razorpay_key_id': Configurations.razorpay_key_id,
                            'amount': int(round(existing.amount * 100)),
                            'currency': Configurations.razorpay_currency,
                        },
                    )
                )
        committed = live_pending.aggregate(total=Sum('amount'))['total'] or 0
        if committed + amount > remaining_due:
            raise ValueError(Constants.payment_in_progress)

        # Commission/payout are always computed off `amount` — the pre-redemption
        # figure — never the post-redemption charge below. A coin redemption is a
        # platform-funded discount: the artist is paid as if the customer paid in full,
        # so redeeming coins never reduces what an artist receives.
        commission_amount, artist_payout_amount = self._commission_split(params.booking_id, booking['artist_id'], amount)

        redemption_tier = None
        charge_amount = amount
        if params.redemption_tier_id is not None:
            redemption_tier = RedemptionTier.objects.filter(
                tier_id=params.redemption_tier_id, is_active=True,
            ).first()
            if not redemption_tier:
                raise ValueError(Constants.redemption_tier_not_found)
            if redemption_tier.rupee_value > amount:
                raise ValueError(Constants.redemption_exceeds_amount)
            charge_amount = amount - redemption_tier.rupee_value

        pending_status = PaymentStatus.objects.filter(name='pending').first()
        payment_id = Payment().create(
            booking_id=params.booking_id,
            customer_id=params.user_id,
            artist_id=booking['artist_id'],
            amount=charge_amount,
            commission_amount=commission_amount,
            artist_payout_amount=artist_payout_amount,
            status_id=pending_status.status_id,
            payment_type=payment_type,
        )

        if charge_amount == 0:
            # Fully covered by redeemed coins (redemption_tier.rupee_value == amount —
            # the only way charge_amount can reach exactly 0, since the tier-exceeds-
            # amount check above already rules out a negative charge). There is
            # nothing left for Razorpay to charge, and its Orders API rejects a ₹0
            # order outright, so no gateway call is made at all — the coins are
            # debited and the payment is settled directly.
            self._debit_redemption_or_fail(
                customer_id=params.user_id,
                coins=redemption_tier.coin_cost,
                transaction_type='REDEMPTION',
                booking_id=params.booking_id,
                payment_id=payment_id,
                rupee_equivalent=redemption_tier.rupee_value,
            )
            paid_status = PaymentStatus.objects.filter(name='paid').first()
            Payment.mark_paid_via_wallet(payment_id=payment_id, status_id=paid_status.status_id)
            notify_artist_booking_paid(params.booking_id)
            return Response(
                status=status.HTTP_201_CREATED,
                data=Utils.success_response_data(
                    message='Payment fully covered by redeemed coins — no payment gateway action needed.',
                    data={
                        'payment_id': payment_id,
                        'amount': 0,
                        'currency': Configurations.razorpay_currency,
                        'coins_redeemed': redemption_tier.coin_cost,
                        'redemption_discount': redemption_tier.rupee_value,
                        'fully_covered_by_coins': True,
                    },
                )
            )

        # Razorpay amounts are in the smallest currency unit (paise for INR), never a
        # client-supplied figure — always derived from the same server-authoritative
        # `charge_amount` computed above (already net of any coin redemption).
        amount_in_paise = int(round(charge_amount * 100))
        try:
            razorpay_order = RazorpayGateway.get_client().order.create(data={
                'amount': amount_in_paise,
                'currency': Configurations.razorpay_currency,
                'receipt': f'payment_{payment_id}',
            })
        except (razorpay.errors.BadRequestError, razorpay.errors.ServerError, razorpay.errors.GatewayError) as e:
            failed_status = PaymentStatus.objects.filter(name='failed').first()
            Payment.mark_failed(payment_id=payment_id, status_id=failed_status.status_id, failure_reason=str(e)[:300])
            raise ValueError('Unable to initiate payment with the payment gateway. Please try again.')

        Payment.set_gateway_order(payment_id=payment_id, gateway='razorpay', gateway_order_id=razorpay_order['id'])

        response_data = {
            'payment_id': payment_id,
            'gateway_order_id': razorpay_order['id'],
            'razorpay_key_id': Configurations.razorpay_key_id,
            'amount': amount_in_paise,
            'currency': Configurations.razorpay_currency,
        }

        if redemption_tier:
            # Coins are only spent once the gateway has actually accepted the order —
            # if RedemptionTier lookup/validation above failed, or the gateway call
            # above failed, no coins were ever touched, so there is nothing to reverse
            # in either of those paths. A failure here (e.g. a genuine balance race)
            # is handled the same way a gateway failure is: mark the payment failed
            # and surface the error, rather than leave a 'pending' payment whose quoted
            # price silently doesn't match what was actually authorized.
            self._debit_redemption_or_fail(
                customer_id=params.user_id,
                coins=redemption_tier.coin_cost,
                transaction_type='REDEMPTION',
                booking_id=params.booking_id,
                payment_id=payment_id,
                rupee_equivalent=redemption_tier.rupee_value,
            )
            response_data['coins_redeemed'] = redemption_tier.coin_cost
            response_data['redemption_discount'] = redemption_tier.rupee_value

        return Response(
            status=status.HTTP_201_CREATED,
            data=Utils.success_response_data(
                message='Payment initiated. Complete payment using the returned order reference.',
                data=response_data,
            )
        )
