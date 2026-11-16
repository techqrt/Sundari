from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from sunndari_apps.customers.dataclasses.request.get.check_availability import CheckAvailabilityRequest


class CheckAvailabilitySerializer(serializers.Serializer):
    artist_id = serializers.IntegerField()
    booking_date = serializers.DateField(input_formats=['%d-%m-%y'])
    # Optional: with them the server's availableSlots fit the appointment (its length and travel buffers) the customer is
    # about to book. Without them the list shows every time an appointment could start at all.
    package_id = serializers.IntegerField(required=False, allow_null=True, default=None)
    addon_ids = serializers.CharField(required=False, allow_blank=True, default='', max_length=100)
    location_type_id = serializers.IntegerField(required=False, allow_null=True, default=None)

    def create(self, validated_data) -> CheckAvailabilityRequest:
        return CheckAvailabilityRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [
            OpenApiParameter(
                name='artist_id', description='ID of the artist to check',
                required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name='booking_date', description='Date to check (DD-MM-YY)',
                required=True, type=OpenApiTypes.DATE, location=OpenApiParameter.QUERY,
            ),
            *CheckAvailabilitySerializer.slot_parameters(),
        ]

    @staticmethod
    def slot_parameters() -> list:
        return [
            OpenApiParameter(
                name='package_id', description='Package about to be booked: availableSlots then fit its length',
                required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name='addon_ids', description='Comma-separated add-on ids that go with the package (they add to its length)',
                required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY,
            ),
            OpenApiParameter(
                name='location_type_id', description='Booking type: a Home Visit adds the artist\'s travel and return buffers',
                required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
            ),
        ]
