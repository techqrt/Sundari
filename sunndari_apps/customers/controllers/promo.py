from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.customers.serializers.request.create.validate_promo import ValidatePromoSerializer
from sunndari_apps.customers.serializers.request.get.get_promos import GetPromosSerializer
from sunndari_apps.customers.serializers.response.get.promo_quote import CustomerPromoQuoteResponseSerializer
from sunndari_apps.customers.serializers.response.get_all.promos import PromosResponseGetAllSerializer
from sunndari_apps.customers.views.promo import CustomerPromoView


class CustomerPromoController:

    @extend_schema(
        description=(
            'The promo codes an admin has listed for customers ("show in app") that you can use now. Pass booking_id to see '
            'only the codes that apply to that booking, each with its discount and the amount payable. Codes that are '
            'not listed still work when typed in (see promo/validate). Nothing is recorded.'
        ),
        parameters=GetPromosSerializer.get_parameters(),
        responses=SwaggerPage.response(response=PromosResponseGetAllSerializer),
        tags=['Customers - Promo Codes'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetPromosSerializer).validate
    def get_all_promos(request: Request) -> Response:
        return CustomerPromoView().get_all_extract(params=request.params)

    @extend_schema(
        description=(
            'Preview a booking with a promo code: the discount and the amount payable, calculated on the server from the '
            'booking and the stored code (nothing the app sends decides an amount). Nothing is recorded; the code is '
            'reserved only when the payment is started and counted as used only when it is paid.'
        ),
        request=ValidatePromoSerializer,
        responses=SwaggerPage.response(response=CustomerPromoQuoteResponseSerializer),
        tags=['Customers - Promo Codes'],
    )
    @api_view(['POST'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=ValidatePromoSerializer).validate
    def validate_promo(request: Request) -> Response:
        return CustomerPromoView().validate_extract(params=request.params)
