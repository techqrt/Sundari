import random
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from sunndari_apps.common.common import Common
from sunndari_apps.common.emailing import EmailDeliveryError, mask_email
from sunndari_apps.common.queueing import enqueue
from sunndari_apps.common.utils import Utils
from sunndari_apps.authentication.models import User
from sunndari_apps.authentication.views import _phone_accounts
from sunndari_apps.authentication.utils import send_otp_sms, send_otp_email
from sunndari_apps.notifications.utils import NotificationService
from sunndari.constants import Constants

OTP_VALID_MINUTES = 10
EMAIL_CHANGE_PURPOSE = 'change the email address on your SUNNDARI account'
MIN_SECONDS_BETWEEN_REQUESTS = 60
MAX_ATTEMPTS = 5


class ContactChangeView:
    """Changing the email / phone number on an account requires a code sent to the NEW
    contact, so a stolen session token alone can't redirect the account's recovery channel."""

    @staticmethod
    def _phone_taken(user: User, phone_number: str) -> bool:
        """Whether another account IN THE SAME ROLE already has this number, however it is written (+91…, 91… or plain).
        One number may hold an Artist and a Customer account, so the other role's account does not count."""
        return _phone_accounts(phone_number, user.role).exclude(user_id=user.user_id).exists()

    @staticmethod
    def _clear_pending(user: User) -> None:
        user.pending_email = None
        user.pending_phone_number = None
        user.contact_otp = None
        user.contact_otp_expiry = None
        user.contact_otp_attempts = 0

    @Common().exception_handler
    def request_extract(self, params):
        with transaction.atomic():
            user = User.objects.select_for_update().get(user_id=params.user_id)
            now = timezone.now()
            if user.contact_otp_requested_at and (now - user.contact_otp_requested_at).total_seconds() < MIN_SECONDS_BETWEEN_REQUESTS:
                raise ValueError(Constants.contact_change_wait)
            if params.email:
                if params.email == user.email:
                    raise ValueError(Constants.contact_change_same)
                if User.objects.filter(email=params.email).exclude(user_id=user.user_id).exists():
                    raise ValueError(Constants.email_not_unique)
            else:
                if params.phone_number == user.phone_number:
                    raise ValueError(Constants.contact_change_same)
                if self._phone_taken(user, params.phone_number):
                    raise ValueError(Constants.mobile_number_not_unique)
            otp = random.randint(100000, 999999)
            self._clear_pending(user)
            user.pending_email = params.email
            user.pending_phone_number = params.phone_number
            user.contact_otp = otp
            user.contact_otp_expiry = now + timedelta(minutes=OTP_VALID_MINUTES)
            user.contact_otp_requested_at = now
            user.save()
        # Sent to the NEW contact, after the state is committed.
        if params.email:
            try:
                send_otp_email(params.email, otp, EMAIL_CHANGE_PURPOSE)
            except EmailDeliveryError:
                # Not delivered, so the pending change is dropped: the code must not stay valid and the
                # one-request-a-minute limit must not block the retry.
                with transaction.atomic():
                    user = User.objects.select_for_update().get(user_id=params.user_id)
                    self._clear_pending(user)
                    user.contact_otp_requested_at = None
                    user.save()
                return Response(
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                    data=Utils.error_response_data(Constants.email_send_failed, [Constants.email_send_failed]),
                )
        else:
            send_otp_sms(params.phone_number, otp)
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.otp_sent))

    @Common().exception_handler
    def verify_extract(self, params):
        failure = None
        old_email = new_email = None
        with transaction.atomic():
            user = User.objects.select_for_update().get(user_id=params.user_id)
            pending = user.pending_email or user.pending_phone_number
            if not pending or user.contact_otp is None:
                failure = Constants.contact_change_invalid
            elif not user.contact_otp_expiry or timezone.now() > user.contact_otp_expiry:
                self._clear_pending(user)
                user.save()
                failure = Constants.contact_change_invalid
            elif user.contact_otp != int(params.otp):
                user.contact_otp_attempts += 1
                if user.contact_otp_attempts >= MAX_ATTEMPTS:
                    # The code is burned after too many guesses — a fresh one must be requested.
                    self._clear_pending(user)
                    failure = Constants.contact_change_locked
                else:
                    failure = Constants.contact_change_invalid
                user.save()
            else:
                if user.pending_email and User.objects.filter(email=user.pending_email).exclude(user_id=user.user_id).exists():
                    self._clear_pending(user)
                    user.save()
                    failure = Constants.email_not_unique
                elif user.pending_phone_number and self._phone_taken(user, user.pending_phone_number):
                    self._clear_pending(user)
                    user.save()
                    failure = Constants.mobile_number_not_unique
                else:
                    changed = 'email' if user.pending_email else 'phone number'
                    previous_email = user.email
                    if user.pending_email:
                        new_email = user.pending_email
                        user.email = user.pending_email
                    else:
                        user.phone_number = user.pending_phone_number
                    # Single use: the code and the pending value are gone the moment they work.
                    self._clear_pending(user)
                    try:
                        with transaction.atomic():
                            user.save()
                        if new_email:
                            old_email = previous_email
                    except IntegrityError:
                        # Someone took this email, or this number in this role, between the check above and the save: the
                        # database has the last word. The change is dropped like any other that fails at confirmation.
                        new_email = None
                        user = User.objects.select_for_update().get(user_id=params.user_id)
                        failure = Constants.email_not_unique if user.pending_email else Constants.mobile_number_not_unique
                        self._clear_pending(user)
                        user.save()
        # Raised only after the transaction committed, so a wrong guess still counts.
        if failure:
            raise ValueError(failure)
        if old_email and old_email.lower() != new_email.lower():
            # The old address is told too: the notification below goes to the NEW one, so without this an account
            # taken over with a stolen session would redirect its email and the real owner would never know.
            from sunndari_apps.notifications.tasks import send_email_change_alert
            enqueue(send_email_change_alert, old_email, mask_email(new_email))
        NotificationService.notify(
            user_id=params.user_id, title='Contact details changed',
            message=f'Your {changed} was changed. If this was not you, contact support.',
            type='contact_changed',
        )
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=f'Your {changed} was updated'))
