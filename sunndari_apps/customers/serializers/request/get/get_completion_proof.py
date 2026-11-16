from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from sunndari_apps.customers.dataclasses.request.get.get_completion_proof import GetCompletionProofRequest


class GetCompletionProofSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()

    def create(self, validated_data) -> GetCompletionProofRequest:
        return GetCompletionProofRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [OpenApiParameter(
            name='booking_id', description='Booking whose completion photo to show',
            required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
        )]
