import json
from datetime import timedelta
from django.core.paginator import Paginator
from django.db import transaction, OperationalError
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from sunndari.config import Configurations
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.common.dataclasses.request.get_all import GetAll
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.artists.dataclasses.request.get.get_booking import GetArtistBookingRequest
from sunndari_apps.artists.dataclasses.request.update.update_booking_status import UpdateBookingStatusRequest
from sunndari_apps.artists.dataclasses.request.update.on_my_way import OnMyWayRequest
from sunndari_apps.artists.dataclasses.request.update.arrived import ArrivedRequest
from sunndari_apps.artists.dataclasses.request.update.verify_start_pin import VerifyStartPinRequest
from sunndari_apps.artists.dataclasses.request.update.verify_completion_pin import VerifyCompletionPinRequest
from sunndari_apps.artists.dataclasses.request.update.request_completion_pin import RequestCompletionPinRequest
from sunndari_apps.artists.dataclasses.request.update.confirm_balance import ConfirmBalanceRequest
from sunndari_apps.artists.serializers.response.get.confirm_balance import ConfirmBalanceResponseSerializer
from sunndari_apps.artists.dataclasses.request.update.request_start_pin import RequestStartPinRequest
from sunndari_apps.artists.dataclasses.request.update.upload_completion_proof import UploadCompletionProofRequest
from sunndari_apps.common.uploads import process_uploaded_image
from sunndari_apps.customers.models.completion_proof import BookingCompletionProof
from sunndari_apps.core.models.location_type import LocationType
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
from sunndari_apps.customers.utils import CustomersUtils
from sunndari_apps.customers.booking_extras import BookingExtras
from sunndari_apps.customers.advance_payment import amount_needed_to_confirm
from sunndari_apps.customers import balance_confirmation
from sunndari_apps.customers.firebase_utils import BookingFirebaseUtils
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.notifications.utils import NotificationService
from sunndari_apps.customers.visit_travel_fee import VisitTravelFee
from sunndari_apps.chat.services import ChatService
from sunndari_apps.customers.serializers.response.get.get_booking import BookingResponseSerializer
from sunndari_apps.customers.serializers.response.get_all.get_all_booking import BookingResponseGetAllSerializer
from sunndari.constants import Constants


class ArtistBookingView:
    def __init__(self):
        self.data_get = Constants.data_get

    @staticmethod
    def _visible(booking_id: int) -> bool:
        """An artist cannot see (or act on) a booking its customer has not paid for."""
        return Booking.objects.filter(booking_id=booking_id).filter(Booking.artist_visible_filter()).exists()

    def _get_artist_id(self, user_id: int) -> int:
        profile = ArtistProfile.objects.filter(user_id=user_id).first()
        if not profile:
            raise ValueError(Constants.artist_not_found)
        return profile.artist_id

    @Common(response_handler=BookingResponseSerializer).exception_handler
    def get_extract(self, params: GetArtistBookingRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id or not self._visible(params.booking_id):
            raise ValueError(Constants.booking_not_found)
        if params.filter_key in Booking.PAYMENT_FILTER_KEYS and not Booking.filter_by_payment(
            Booking.objects.filter(booking_id=params.booking_id), params.filter_value,
        ).exists():
            raise ValueError(Constants.booking_not_found)
        Booking.with_display_expiry([booking])
        columns = [c for c in params.values.split(',') if c]
        mapper_columns, extra_columns = BookingExtras.split_columns(columns, for_artist=True)
        utils = CustomersUtils(entity='booking', columns_required=mapper_columns)
        data = BookingExtras.attach(
            [booking], [json.loads(utils.mapper([booking]))[0]], for_artist=True, only=extra_columns or None,
        )[0]
        if columns:
            data = {key: data[key] for key in data if key in columns}
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message=self.data_get, data=data)
        )

    @Common(response_handler=BookingResponseGetAllSerializer).exception_handler
    def get_all_extract(self, params: GetAll):
        artist_id = self._get_artist_id(user_id=params.user_id)
        reversed_mapped = CustomersUtils.reverse_mapper('booking', [params.sort_by, params.filter_key])
        raw = Booking.get_all(
            artist_id=artist_id,
            payment_status=params.filter_value if params.filter_key in Booking.PAYMENT_FILTER_KEYS else '',
            sort_by=reversed_mapped.get(params.sort_by, ''),
            sort_order=params.sort_order,
            filter_key=reversed_mapped.get(params.filter_key, ''),
            filter_value=params.filter_value,
            search_key=params.search_key,
        )
        pages = Paginator(raw, per_page=params.limit)
        if pages.num_pages < params.page_num:
            raise ValueError('Page limit exceeded!')
        page_data = list(pages.page(params.page_num))
        Booking.with_display_expiry(page_data)
        utils = CustomersUtils(entity='booking')
        data = BookingExtras.attach(page_data, json.loads(utils.mapper(page_data)), for_artist=True)
        data = Utils.add_page_parameter(
            final_data=data,
            page_num=params.page_num,
            total_page=pages.num_pages,
            present_url=params.present_url,
            next_page_required=pages.num_pages != params.page_num,
        )
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message=self.data_get, data=data)
        )

    @Common().exception_handler
    def update_status_extract(self, params: UpdateBookingStatusRequest):
        # Accept/decline/cancel decisions are made under a row lock so two simultaneous
        # requests (artist accepts while the customer cancels, or a double tap) can't both
        # read the same state and both succeed.
        with transaction.atomic():
            Booking.objects.select_for_update().filter(booking_id=params.booking_id).first()
            return self._update_status_locked(params)

    def _update_status_locked(self, params: UpdateBookingStatusRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id or not self._visible(params.booking_id):
            raise ValueError(Constants.booking_not_found)

        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()

        # An artist whose bookings are off, who was switched off by an admin, or whose registration payment is not
        # settled cannot accept a request. Only accepting is blocked: declining, cancelling, starting and completing
        # existing bookings stay allowed, so nothing already booked is disturbed.
        if params.status == 'confirmed':
            block_reason = ArtistProfile.accept_block_reason(artist_id)
            if block_reason:
                raise ValueError(block_reason)

        # Accepting is the only forward-progressing move this generic endpoint can make
        # (cancelling/no-show are closing moves, always allowed even on an expired
        # booking) — block it once the booking's own window has elapsed, rather than
        # waiting for the sweep cron to catch up.
        if params.status == 'confirmed' and Booking.is_past_missed_deadline(booking['booking_date'], booking['start_time']):
            raise ValueError(Constants.booking_expired)

        # The core payment invariant: a booking may not become 'confirmed' (real) until
        # it has been paid in full. Counts cash paid PLUS any coin-redeemed value
        # settled on a successful payment — total_paid_for_booking() alone would
        # understate this whenever redemption was used, permanently blocking
        # confirmation of a booking the customer genuinely paid in full (cash + coins).
        if params.status == 'confirmed':
            total_settled = Payment.total_settled_for_booking(booking_id=params.booking_id)
            # An advance-payment booking may be accepted once its advance is settled; the rest is handed to the artist
            # at the end of the service. Every other booking still needs its whole total.
            if total_settled < amount_needed_to_confirm(params.booking_id, booking['total_amount']):
                raise ValueError(Constants.payment_required_to_confirm)

        allowed = Booking.ARTIST_TRANSITIONS.get(current_status, [])
        if params.status not in allowed:
            next_steps = ', '.join(f"'{s}'" for s in allowed) if allowed else 'none — this booking is in a final state'
            raise ValueError(
                f"Cannot set status to '{params.status}' — booking is currently '{current_status}'. "
                f"Allowed next status: {next_steps}."
            )

        new_status = BookingStatus.objects.filter(name=params.status).first()
        Booking.update_status(
            booking_id=params.booking_id,
            status_id=new_status.status_id,
            cancelled_by='artist' if params.status == 'cancelled' else None,
            cancellation_reason=(params.reason or None) if params.status == 'cancelled' else None,
        )
        if params.status == 'cancelled':
            refunded_status = PaymentStatus.objects.filter(name='refunded').first()
            if refunded_status:
                Payment.mark_refunded(booking_id=params.booking_id, status_id=refunded_status.status_id)
            # Same reversal as the customer-initiated cancel path
            # (BookingView.cancel_extract) — an artist rejecting/cancelling a booking
            # triggers the exact same full refund above, so any coins the customer
            # redeemed against it must come back here too, not just on their own
            # cancellation path.
            CustomerWallet.reverse_all_redemptions_for_booking(booking_id=params.booking_id)
            VisitTravelFee.hand_over(params.booking_id)     # the visit's travel fee moves on if this booking carried it unpaid
        if params.status == 'confirmed':
            NotificationService.notify(
                user_id=booking['customer_id'],
                title='Booking confirmed',
                message=f"Your booking for {booking['booking_date']} has been confirmed.",
                type='booking_confirmed',
                booking_id=params.booking_id,
            )
        if params.status == 'cancelled':
            NotificationService.notify(
                user_id=booking['customer_id'],
                title='Booking cancelled',
                message=f"Your booking for {booking['booking_date']} was cancelled by the artist.",
                type='booking_cancelled',
                booking_id=params.booking_id,
            )
        if params.status == 'completed':
            ChatService.close_conversation(booking_id=params.booking_id)
            NotificationService.notify(
                user_id=booking['customer_id'],
                title='Booking completed',
                message=f"Your booking for {booking['booking_date']} is complete.",
                type='booking_completed',
                booking_id=params.booking_id,
            )
        if params.status == 'no_show':
            NotificationService.notify(
                user_id=booking['customer_id'],
                title='Marked as no-show',
                message=f"You were marked as a no-show for your booking on {booking['booking_date']}.",
                type='booking_no_show',
                booking_id=params.booking_id,
            )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Booking status updated successfully')
        )

    @Common().exception_handler
    def on_my_way_extract(self, params: OnMyWayRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)

        if self._is_in_salon(booking):
            raise ValueError(Constants.in_salon_no_travel_steps)
        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'confirmed' or booking['on_my_way_at'] is not None:
            raise ValueError(Constants.on_my_way_not_allowed)

        if Booking.is_past_missed_deadline(booking['booking_date'], booking['start_time']):
            raise ValueError(Constants.booking_expired)

        booking_start = Booking.to_aware(booking['booking_date'], booking['start_time'])
        window_opens_at = booking_start - timedelta(hours=Configurations.on_my_way_window_hours)
        if timezone.now() < window_opens_at:
            raise ValueError(Constants.on_my_way_too_early)

        Booking.mark_on_my_way(booking_id=params.booking_id)
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Your artist is on the way',
            message=f"Your artist is on the way for your booking on {booking['booking_date']}.",
            type='artist_on_the_way',
            booking_id=params.booking_id,
        )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Marked as on the way')
        )

    @Common().exception_handler
    def arrived_extract(self, params: ArrivedRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)

        if self._is_in_salon(booking):
            raise ValueError(Constants.in_salon_no_travel_steps)
        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'confirmed' or booking['on_my_way_at'] is None or booking['arrived_at'] is not None:
            raise ValueError(Constants.arrived_not_allowed)

        if Booking.is_past_missed_deadline(booking['booking_date'], booking['start_time']):
            raise ValueError(Constants.booking_expired)

        # The artist no longer enters the Booking OTP: arriving now goes straight to the Start
        # Service PIN for the customer. Kept (commented) so the step can be switched back on.
        # if Booking.is_booking_otp_locked(booking_id=params.booking_id):
        #     raise ValueError(Constants.account_locked)
        #
        # otp_valid = (
        #     booking['booking_otp'] is not None
        #     and booking['booking_otp'] == params.booking_otp
        #     and booking['booking_otp_expiry'] is not None
        #     and timezone.now() <= booking['booking_otp_expiry']
        # )
        # if not otp_valid:
        #     Booking.record_booking_otp_failure(booking_id=params.booking_id)
        #     raise ValueError(Constants.otp_invalid)

        Booking.confirm_arrival(
            booking_id=params.booking_id, booking_date=booking['booking_date'], end_time=booking['end_time'],
        )
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Your artist has arrived',
            message=f"Your artist has arrived for your booking on {booking['booking_date']}.",
            type='artist_arrived',
            booking_id=params.booking_id,
        )
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Start Service PIN ready',
            message='Share your Start Service PIN with the artist to begin the service.',
            type='start_pin_ready',
            booking_id=params.booking_id,
        )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Arrival confirmed')
        )

    @Common().exception_handler
    def verify_start_pin_extract(self, params: VerifyStartPinRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)

        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'confirmed':
            raise ValueError(Constants.start_pin_verify_not_allowed)
        if booking['arrived_at'] is None:
            # No arrival: only an In-Salon booking may start, and only once its PIN was requested (Start Service).
            if not self._is_in_salon(booking):
                raise ValueError(Constants.start_pin_verify_not_allowed)
            if booking['start_service_pin'] is None:
                raise ValueError(Constants.start_pin_not_requested)

        # No missed-deadline guard here, deliberately: arrived_at can only have been set
        # by a real, OTP-verified, timestamped arrival that itself already had to happen
        # before the deadline (arrived_extract enforces that). Once that legitimate
        # on-site interaction has begun, blocking its next step just because the clock
        # ticked over while the customer looked up their PIN would strand a real
        # appointment — the same failure mode already ruled out for in_progress bookings.

        if Booking.is_start_pin_locked(booking_id=params.booking_id):
            raise ValueError(Constants.account_locked)

        pin_valid = (
            booking['start_service_pin'] is not None
            and booking['start_service_pin'] == params.start_service_pin
            and booking['start_pin_expiry'] is not None
            and timezone.now() <= booking['start_pin_expiry']
        )
        if not pin_valid:
            Booking.record_start_pin_failure(booking_id=params.booking_id)
            raise ValueError(Constants.start_pin_invalid)

        in_progress_status = BookingStatus.objects.filter(name='in_progress').first()
        Booking.start_service(
            booking_id=params.booking_id,
            in_progress_status_id=in_progress_status.status_id,
            booking_date=booking['booking_date'],
            end_time=booking['end_time'],
        )
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Service started',
            message=f"Your service for the booking on {booking['booking_date']} has started.",
            type='service_started',
            booking_id=params.booking_id,
        )
        # The Completion PIN is issued (and the customer told) only when the artist taps
        # "Complete service" — see request_completion_pin_extract.
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Service started')
        )

    @staticmethod
    def _is_in_salon(booking: dict) -> bool:
        return LocationType.objects.filter(
            location_type_id=booking['location_type_id'], name=LocationType.IN_SALON,
        ).exists()

    @Common().exception_handler
    def request_start_pin_extract(self, params: RequestStartPinRequest):
        """In-Salon only: the artist taps 'Start Service' once the customer is there. The Start PIN is generated and sent
        to the customer, who reads it out; the artist then enters it with start_pin/verify. (Home Visits get their PIN when
        the artist taps Arrived.)"""
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)
        if not self._is_in_salon(booking):
            raise ValueError(Constants.start_pin_request_in_salon_only)

        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'confirmed':
            raise ValueError(Constants.start_pin_request_not_allowed)
        if Booking.is_past_missed_deadline(booking['booking_date'], booking['start_time']):
            raise ValueError(Constants.booking_expired)
        booking_start = Booking.to_aware(booking['booking_date'], booking['start_time'])
        if timezone.now() < booking_start - timedelta(hours=Configurations.on_my_way_window_hours):
            raise ValueError(Constants.start_too_early)

        # Asking again re-sends the notification (the PIN itself is kept), but not more than once a minute.
        if Notification.objects.filter(
            booking_id=params.booking_id, type='start_pin_ready',
            created_at__gte=timezone.now() - timedelta(seconds=Configurations.otp_resend_seconds),
        ).exists():
            raise ValueError(Constants.contact_change_wait)

        Booking.issue_start_pin(
            booking_id=params.booking_id, booking_date=booking['booking_date'], end_time=booking['end_time'],
        )
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Start Service PIN ready',
            message='Share your Start Service PIN with the artist to begin the service.',
            type='start_pin_ready',
            booking_id=params.booking_id,
        )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Start Service PIN sent to the customer')
        )

    @Common().exception_handler
    def upload_completion_proof_extract(self, params: UploadCompletionProofRequest, photo):
        """The artist's photo of the finished service. Allowed for their own booking while the service is in progress
        (so before the booking is completed, and not for one that never started); adding another replaces it. Stored
        privately, optimised, with no location or camera data. The completion PIN cannot be requested or accepted
        without it. The server cannot tell a camera shot from a gallery picture: 'camera only' is the app's rule."""
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)
        if not photo:
            raise ValueError(Constants.file_required)
        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'in_progress':
            raise ValueError(Constants.completion_proof_not_allowed)
        photo = process_uploaded_image(photo)
        with transaction.atomic():
            BookingCompletionProof.save_photo(booking_id=params.booking_id, photo=photo)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Completion photo uploaded')
        )

    @Common(response_handler=ConfirmBalanceResponseSerializer).exception_handler
    def confirm_balance_extract(self, params: ConfirmBalanceRequest):
        """The artist's answer about the rest of an advance booking: Yes (received) or No (not received). See
        customers/balance_confirmation.py for the rules. The reply is the booking's money picture after the answer."""
        artist_id = self._get_artist_id(user_id=params.user_id)
        balance_confirmation.confirm(
            booking_id=params.booking_id, artist_id=artist_id, user_id=params.user_id, received=params.received,
        )
        raw = Booking.get(booking_id=params.booking_id)
        row = BookingExtras.attach(
            [raw], [{}], for_artist=True, only=[BookingExtras.PAYMENT_COLUMN, BookingExtras.SUMMARY_COLUMN],
        )[0]
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Remaining payment recorded', data=row),
        )

    @Common().exception_handler
    def request_completion_pin_extract(self, params: RequestCompletionPinRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)

        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'in_progress':
            raise ValueError(Constants.completion_pin_request_not_allowed)
        if Configurations.completion_proof_required and not BookingCompletionProof.exists_for(params.booking_id):
            raise ValueError(Constants.completion_proof_required)
        # An advance booking cannot be completed until the artist has said whether the rest was received (either answer will do).
        if balance_confirmation.answer_still_needed(params.booking_id) is not None:
            raise ValueError(Constants.balance_answer_required)

        # Asking again re-sends the notification (the PIN itself is kept), but not more than once
        # a minute. The last send time is read from the notifications already stored.
        if Notification.objects.filter(
            booking_id=params.booking_id, type='completion_pin_ready',
            created_at__gte=timezone.now() - timedelta(seconds=Configurations.otp_resend_seconds),
        ).exists():
            raise ValueError(Constants.contact_change_wait)

        Booking.issue_completion_pin(
            booking_id=params.booking_id, booking_date=booking['booking_date'], end_time=booking['end_time'],
        )
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Completion PIN ready',
            message='Your artist has finished the service. Share your Completion PIN with them to complete it.',
            type='completion_pin_ready',
            booking_id=params.booking_id,
        )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Completion PIN sent to the customer')
        )

    @Common().exception_handler
    def verify_completion_pin_extract(self, params: VerifyCompletionPinRequest):
        artist_id = self._get_artist_id(user_id=params.user_id)
        booking = Booking.get_lifecycle_state(booking_id=params.booking_id)
        if not booking or booking['artist_id'] != artist_id:
            raise ValueError(Constants.booking_not_found)

        current_status = BookingStatus.objects.filter(
            status_id=booking['status_id'],
        ).values_list('name', flat=True).first()
        if current_status != 'in_progress':
            raise ValueError(Constants.completion_pin_verify_not_allowed)
        if Configurations.completion_proof_required and not BookingCompletionProof.exists_for(params.booking_id):
            raise ValueError(Constants.completion_proof_required)
        if balance_confirmation.answer_still_needed(params.booking_id) is not None:
            raise ValueError(Constants.balance_answer_required)

        if booking['completion_pin'] is None:
            raise ValueError(Constants.completion_pin_not_requested)

        if Booking.is_completion_pin_locked(booking_id=params.booking_id):
            raise ValueError(Constants.account_locked)

        pin_valid = (
            booking['completion_pin'] is not None
            and booking['completion_pin'] == params.completion_pin
            and booking['completion_pin_expiry'] is not None
            and timezone.now() <= booking['completion_pin_expiry']
        )
        if not pin_valid:
            Booking.record_completion_pin_failure(booking_id=params.booking_id)
            raise ValueError(Constants.completion_pin_invalid)

        completed_status = BookingStatus.objects.filter(name='completed').first()
        total_amount = Booking.objects.filter(
            booking_id=params.booking_id,
        ).values_list('total_amount', flat=True).first()
        # Cashback is credited in the same atomic block as the completion itself
        # (unlike the notification/Firebase sync below, which are allowed to fail
        # without undoing completion) — a booking's completion is expected to
        # guarantee its cashback, so a wallet-credit failure rolls the whole thing
        # back and leaves the Completion PIN usable again for the artist to retry.
        try:
            with transaction.atomic():
                # Everything above this point was read without any lock — two
                # requests whose reads overlap (a network-retried duplicate, a
                # double-tap before the first response returns, or genuine
                # concurrency) could otherwise both pass the same status/PIN checks
                # and both reach here, each independently completing the booking and
                # crediting cashback a second time. Locking the row and re-checking
                # its live PIN/status closes that race: only the first request to
                # actually acquire the lock still finds a matching, unconsumed PIN —
                # a second request arrives here to find the PIN already nulled by the
                # first (Booking.complete_service consumes it), so this re-check
                # fails and it is rejected exactly like a stale/already-used PIN,
                # never reaching complete_service()/award_cashback() a second time.
                locked_booking = Booking.objects.select_for_update().get(booking_id=params.booking_id)
                pin_still_valid = (
                    locked_booking.status_id == booking['status_id']
                    and locked_booking.completion_pin is not None
                    and locked_booking.completion_pin == params.completion_pin
                    and locked_booking.completion_pin_expiry is not None
                    and timezone.now() <= locked_booking.completion_pin_expiry
                )
                if not pin_still_valid:
                    raise ValueError(Constants.completion_pin_invalid)

                Booking.complete_service(booking_id=params.booking_id, completed_status_id=completed_status.status_id)
                # An advance booking earns its cashback once the balance is received (see balance_confirmation).
                if balance_confirmation.cashback_allowed(params.booking_id):
                    CustomerWallet.award_cashback(
                        customer_id=booking['customer_id'], booking_id=params.booking_id, service_amount=total_amount,
                    )
        except OperationalError:
            # A genuinely concurrent request is holding the same lock (SQLite's
            # "database is locked" under contention, or a Postgres lock-timeout/
            # serialization failure) — nothing committed, the Completion PIN is
            # still valid, so this is a clean, retry-friendly rejection rather than
            # the raw driver error Common().exception_handler's generic branch would
            # otherwise surface.
            raise ValueError(Constants.wallet_busy_please_retry)
        ChatService.close_conversation(booking_id=params.booking_id)
        NotificationService.notify(
            user_id=booking['customer_id'],
            title='Booking completed',
            message=f"Your booking for {booking['booking_date']} is complete.",
            type='booking_completed',
            booking_id=params.booking_id,
        )
        BookingFirebaseUtils.sync_booking(booking_id=params.booking_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Service completed')
        )
