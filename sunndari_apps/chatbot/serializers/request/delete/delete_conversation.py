from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes

from sunndari_apps.chatbot.dataclasses.request.delete.delete_conversation import DeleteConversationRequest


class DeleteConversationSerializer(serializers.Serializer):
    conversation_id = serializers.IntegerField(min_value=1)

    def create(self, validated_data) -> DeleteConversationRequest:
        return DeleteConversationRequest(**validated_data)

    @staticmethod
    def get_parameters() -> list:
        return [OpenApiParameter(name='conversation_id', required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY)]
