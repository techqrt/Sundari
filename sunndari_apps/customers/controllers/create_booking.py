from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.customers.serializers.request.create.create_booking import CreateBookingSerializer
from sunndari_apps.customers.views.create_booking import CreateBookingView


class CreateBookingController:

    @extend_schema(
        description=(
            'Create a booking request for an artist package. Slot is locked for 15 minutes '
            'pending payment; still-pending bookings auto-cancel after that. Home Visit and On-Site Event need '
            'address_id (your own address) and refuse salon_address_id. In-Salon needs salon_address_id, one of '
            'the booked artist\'s active salon addresses (listed by the artist page), and ignores address_id; '
            'no salon is ever picked for you. payment_option is full (default) or advance: advance fixes the online part at '
            '20% of the total on the server and the rest is handed to the artist at the end of the service; the response '
            'returns paymentOption, advanceAmount and balanceAmount. An amount too small for an advance is refused.'
        ),
        request=CreateBookingSerializer,
        responses=SwaggerPage.response(description='Slot locked for 15 minutes pending payment'),
        tags=['Customers - Booking'],
    )
    @api_view(['POST'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=CreateBookingSerializer).validate
    def create_booking(request: Request) -> Response:
        return CreateBookingView().create_extract(params=request.params)
