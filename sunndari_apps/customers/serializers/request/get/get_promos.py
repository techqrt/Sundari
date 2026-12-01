from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from sunndari.config import Configurations
from sunndari_apps.customers.dataclasses.request.get.get_promos import GetPromosRequest


class GetPromosSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField(required=False)
    page_num = serializers.IntegerField(default=1, min_value=1)
    limit = serializers.IntegerField(default=Configurations.pagination_count, min_value=1, max_value=Configurations.pagination_max)

    def create(self, validated_data) -> GetPromosRequest:
        return GetPromosRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [
            OpenApiParameter(
                name='booking_id', required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
                description='Only the codes that apply to this booking of the customer, each with its discount and payable amount',
            ),
            OpenApiParameter(name='page_num', description='Page number', required=False, type=OpenApiTypes.INT,
                             location=OpenApiParameter.QUERY),
            OpenApiParameter(name='limit', description='Records per page', required=False, type=OpenApiTypes.INT,
                             location=OpenApiParameter.QUERY, default=Configurations.pagination_count),
        ]
