import re

from rest_framework import serializers
from sunndari.config import Configurations
from sunndari_apps.chatbot.customer_location import clean_city
from sunndari_apps.chatbot.dataclasses.request.create.send_message import SendMessageRequest

# Control characters (a NUL, an escape code) have no place in a chat message; ordinary new lines and tabs stay.
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


class SendMessageSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=Configurations.chatbot_max_message_chars, trim_whitespace=True)
    conversation_id = serializers.IntegerField(required=False, min_value=1)
    # Made up by the app for each message it sends (a UUID is fine). Sending the same one again, after a lost reply or a double tap,
    # returns the answer already given instead of asking the model a second time.
    client_message_id = serializers.RegexField(r'^[A-Za-z0-9_-]{1,64}$', required=False, max_length=64)

    # The city the customer has selected in the app, or the one their phone's location resolved to. It is what "my city" and "near me"
    # mean. Optional; send the current one with every message (it is never remembered between messages). A value that is not a
    # plain city name is ignored, not refused, so an odd place name from the phone never stops the chat.
    current_city = serializers.CharField(required=False, allow_blank=True, allow_null=True, max_length=200)

    def validate_current_city(self, value):
        return clean_city(value)

    def validate_message(self, value):
        value = _CONTROL.sub('', value).strip()
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value

    def create(self, validated_data) -> SendMessageRequest:
        return SendMessageRequest(**validated_data)
