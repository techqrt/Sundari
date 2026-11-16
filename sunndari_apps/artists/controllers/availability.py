from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.common.serializers.request.get_all import GetAllSerializer
from sunndari_apps.artists.serializers.request.create.set_schedule import SetScheduleSerializer
from sunndari_apps.artists.serializers.request.delete.remove_schedule import RemoveScheduleSerializer
from sunndari_apps.artists.serializers.request.create.add_block import AddBlockSerializer
from sunndari_apps.artists.serializers.request.delete.remove_block import RemoveBlockSerializer
from sunndari_apps.artists.serializers.request.get.get_day_slots import GetDaySlotsSerializer
from sunndari_apps.customers.serializers.response.get.check_availability import AvailabilityResponseSerializer
from sunndari_apps.artists.views.availability import AvailabilityView


class AvailabilityController:

    @extend_schema(
        description=(
            "Your own day as customers see it: the working window, booked and blocked ranges, and availableSlots, the "
            "start times (every 30 minutes) at which an appointment can be booked right now. It is the same answer the "
            "customer availability call gives for you, built by the same code, so the two apps always agree. Optional "
            "package_id (with addon_ids and location_type_id) makes the list fit that appointment's length and travel "
            "buffers; without them it shows every time an appointment could start at all. Never cached."
        ),
        parameters=GetDaySlotsSerializer.get_parameters(),
        responses=SwaggerPage.response(response=AvailabilityResponseSerializer),
        tags=['Artists - Availability'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetDaySlotsSerializer).validate
    def get_day_slots(request: Request) -> Response:
        return AvailabilityView().day_slots_extract(params=request.params)

    @extend_schema(
        description='Set or replace a recurring availability slot for a day of the week.',
        request=SetScheduleSerializer,
        responses=SwaggerPage.response(description='Schedule set successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['POST'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=SetScheduleSerializer).validate
    def set_schedule(request: Request) -> Response:
        return AvailabilityView().set_schedule_extract(params=request.params)

    @extend_schema(
        description='Remove recurring availability for a specific day.',
        parameters=RemoveScheduleSerializer.get_parameters(),
        responses=SwaggerPage.response(description='Schedule removed successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['DELETE'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=RemoveScheduleSerializer).validate
    def remove_schedule(request: Request) -> Response:
        return AvailabilityView().remove_schedule_extract(params=request.params)

    @extend_schema(
        description='Get all recurring availability schedules for own artist profile.',
        responses=SwaggerPage.response(description='Data fetched successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetAllSerializer).validate
    def get_all_schedules(request: Request) -> Response:
        return AvailabilityView().get_all_schedules_extract(params=request.params)

    @extend_schema(
        description='Block a date (overrides recurring schedule). Send start_time and end_time (HH:MM:SS) together to block only those hours; leave both out to block the whole day. A date can hold several blocks.',
        request=AddBlockSerializer,
        responses=SwaggerPage.response(description='Date blocked successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['POST'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=AddBlockSerializer).validate
    def add_block(request: Request) -> Response:
        return AvailabilityView().add_block_extract(params=request.params)

    @extend_schema(
        description='Unblock a date: removes every block on block_date, whole-day and timed.',
        parameters=RemoveBlockSerializer.get_parameters(),
        responses=SwaggerPage.response(description='Date unblocked successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['DELETE'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=RemoveBlockSerializer).validate
    def remove_block(request: Request) -> Response:
        return AvailabilityView().remove_block_extract(params=request.params)

    @extend_schema(
        description='Get all blocks for own artist profile. startTime/endTime are null for a whole-day block.',
        responses=SwaggerPage.response(description='Data fetched successfully'),
        tags=['Artists - Availability'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetAllSerializer).validate
    def get_all_blocks(request: Request) -> Response:
        return AvailabilityView().get_all_blocks_extract(params=request.params)
