from rest_framework import serializers
from sunndari.config import Configurations
from sunndari_apps.help_center.dataclasses.request.create.create_message import CreateMessageRequest


class SupportCreateMessageSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=Configurations.chat_message_max_length)
    subject = serializers.CharField(max_length=150, required=False, allow_blank=True, allow_null=True)
    # Write into this support ticket's own conversation instead of the running help-center chat. Must be the sender's own ticket.
    ticket_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    def create(self, validated_data) -> CreateMessageRequest:
        return CreateMessageRequest(**validated_data)
