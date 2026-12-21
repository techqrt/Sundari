from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from sunndari.config import Configurations
from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.customers.dataclasses.request.get.search_artist import SearchArtistRequest


class SearchArtistSerializer(serializers.Serializer):
    values = serializers.CharField(max_length=200, required=False, default='')
    page_num = serializers.IntegerField(default=1, min_value=1)
    limit = serializers.IntegerField(default=Configurations.pagination_count, min_value=1, max_value=Configurations.pagination_max)
    sort_by = serializers.ChoiceField(choices=['rating', 'price', 'experience', 'name'], required=False, default='rating')
    sort_order = serializers.ChoiceField(choices=['asc', 'desc'], required=False, default='desc')
    search_key = serializers.CharField(max_length=100, required=False, default='')
    city = serializers.CharField(max_length=100, required=False, default='')
    category_id = serializers.IntegerField(required=False)
    sub_category_id = serializers.IntegerField(required=False)
    category_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    sub_category_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    min_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    max_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    min_rating = serializers.DecimalField(max_digits=3, decimal_places=2, required=False)

    def create(self, validated_data) -> SearchArtistRequest:
        return SearchArtistRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        params = SwaggerPage.get_all_parameters()
        params.append(OpenApiParameter(
            name='city', description='Only artists who serve this city (their active service areas; the city they registered in does not matter). Whole city name, case ignored',
            required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='category_id', description='Filter by service category. A makeup type saved on a package (Regular, HD, Airbrush…) counts for its own category too',
            required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='sub_category_id', description='Filter by service sub-category, including a makeup type saved on a package. With category_id both must match the same package',
            required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='category_name', description='Filter by service category name, e.g. Makeup Type (exact name, capital letters ignored). '
                                              'Use it instead of category_id; category_id wins if both are sent. An unknown name finds nobody',
            required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='sub_category_name', description='Filter by service name, e.g. HD Makeup (exact name, capital letters ignored). '
                                                  'Use it instead of sub_category_id; sub_category_id wins if both are sent. An unknown name finds nobody',
            required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='min_price', description='Minimum starting package price',
            required=False, type=OpenApiTypes.NUMBER, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='max_price', description='Maximum starting package price',
            required=False, type=OpenApiTypes.NUMBER, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='min_rating', description='Minimum average rating',
            required=False, type=OpenApiTypes.NUMBER, location=OpenApiParameter.QUERY,
        ))
        params.append(OpenApiParameter(
            name='sort_by', description='rating (default) / price / experience / name',
            required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY,
        ))
        return params
