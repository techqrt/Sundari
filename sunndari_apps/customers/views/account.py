from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from sunndari_apps.authentication.models import User
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.customers.models import Booking
from sunndari.constants import Constants
from sunndari_apps.chatbot.models import ChatbotConversation


class CustomerAccountView:
    """A customer deleting their own account. Nothing is erased: the user is kept exactly as it is (bookings, payments,
    reviews, addresses and the coin wallet point at it), the account is switched off. A switched-off account cannot log in
    and its tokens stop working. The customer can come back with the same phone number (see authentication)."""

    @Common().exception_handler
    def delete_extract(self, params):
        if params.target_user_id != params.user_id:
            raise ValueError(Constants.account_delete_not_yours)
        with transaction.atomic():
            user = User.objects.select_for_update().filter(user_id=params.user_id, is_active=True, role='customer').first()
            if user is None:
                raise ValueError(Constants.user_not_found)
            if Booking.objects.filter(customer_id=user.user_id).filter(Booking.blocking_filter()).exists():
                raise ValueError(Constants.customer_has_open_bookings)
            # Tokens and the device token are cleared so nothing issued before can be used and no push reaches the device;
            # a waiting login code is cleared so an old one cannot bring the account back.
            User.objects.filter(user_id=user.user_id).update(
                is_active=False, self_deactivated_at=timezone.now(), access_token='', refresh_token='', fcm_token=None,
                otp=None, otp_expiry=None,
            )
            # What the person said to the AI assistant is private and goes with the account (the content-free usage log stays, so the
            # limits cannot be reset by deleting and coming back).
            ChatbotConversation.delete_for_user(user.user_id)
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message='Account deleted successfully')
        )
