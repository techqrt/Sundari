from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes

from sunndari_apps.artists.dataclasses.request.get.get_day_slots import GetDaySlotsRequest
from sunndari_apps.customers.serializers.request.get.check_availability import CheckAvailabilitySerializer


class GetDaySlotsSerializer(serializers.Serializer):
    booking_date = serializers.DateField(input_formats=['%d-%m-%y'])
    package_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    addon_ids = serializers.CharField(required=False, allow_blank=True, default='', max_length=100)
    location_type_id = serializers.IntegerField(required=False, allow_null=True, default=None)

    def create(self, validated_data) -> GetDaySlotsRequest:
        return GetDaySlotsRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [
            OpenApiParameter(
                name='booking_date', description='Date to check (DD-MM-YY)',
                required=True, type=OpenApiTypes.DATE, location=OpenApiParameter.QUERY,
            ),
            *CheckAvailabilitySerializer.slot_parameters(),
        ]
