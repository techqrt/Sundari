from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes

from sunndari.config import Configurations
from sunndari_apps.chatbot.dataclasses.request.get.list_chatbot import ListConversationsRequest, ListMessagesRequest


class ListConversationsSerializer(serializers.Serializer):
    page_num = serializers.IntegerField(default=1, min_value=1)
    limit = serializers.IntegerField(default=Configurations.pagination_count, min_value=1, max_value=Configurations.pagination_max)

    def create(self, validated_data) -> ListConversationsRequest:
        return ListConversationsRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [
            OpenApiParameter(name='page_num', required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY),
            OpenApiParameter(name='limit', required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
                             default=Configurations.pagination_count),
        ]


class ListMessagesSerializer(serializers.Serializer):
    conversation_id = serializers.IntegerField(min_value=1)
    page_num = serializers.IntegerField(default=1, min_value=1)
    limit = serializers.IntegerField(default=30, min_value=1, max_value=Configurations.pagination_max)
    sort_order = serializers.ChoiceField(choices=['asc', 'desc'], required=False, default='asc')

    def create(self, validated_data) -> ListMessagesRequest:
        return ListMessagesRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [
            OpenApiParameter(name='conversation_id', required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY),
            OpenApiParameter(name='page_num', required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY),
            OpenApiParameter(name='limit', description='Messages per page (default 30)', required=False, type=OpenApiTypes.INT,
                             location=OpenApiParameter.QUERY, default=30),
            OpenApiParameter(name='sort_order', description='asc (oldest first, default) or desc (newest first)', required=False,
                             type=str, enum=['asc', 'desc'], location=OpenApiParameter.QUERY),
        ]
