import re

from rest_framework import serializers
from sunndari.config import Configurations
from sunndari_apps.chatbot.dataclasses.request.create.send_message import SendMessageRequest

# Control characters (a NUL, an escape code) have no place in a chat message; ordinary new lines and tabs stay.
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class SendMessageSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=Configurations.chatbot_max_message_chars, trim_whitespace=True)
    conversation_id = serializers.IntegerField(required=False, min_value=1)

    def validate_message(self, value):
        value = _CONTROL.sub('', value).strip()
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value

    def create(self, validated_data) -> SendMessageRequest:
        return SendMessageRequest(**validated_data)
