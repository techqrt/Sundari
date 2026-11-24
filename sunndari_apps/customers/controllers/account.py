from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.customers.serializers.request.delete.delete_account import DeleteCustomerAccountSerializer
from sunndari_apps.customers.views.account import CustomerAccountView


class CustomerAccountController:

    @extend_schema(
        description=(
            'Delete your own customer account. The account is switched off, not erased: you can no longer log in, and your '
            'bookings, payments, reviews and coins keep their history. You can come back later with the same phone number. '
            'user_id must be your own (another id returns "You can only delete your own account"). The account cannot be '
            'deleted while a paid, confirmed or in-progress booking is still open.'
        ),
        parameters=DeleteCustomerAccountSerializer.get_parameters(),
        responses=SwaggerPage.response(description='Account deleted successfully'),
        tags=['Customers - Account'],
    )
    @api_view(['DELETE'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=DeleteCustomerAccountSerializer).validate
    def delete_account(request: Request) -> Response:
        return CustomerAccountView().delete_extract(params=request.params)
