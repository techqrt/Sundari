from rest_framework import serializers


class ChatbotUserMessageSerializer(serializers.Serializer):
    messageId = serializers.IntegerField()
    text = serializers.CharField()
    createdAt = serializers.DateTimeField()


class ChatbotAnswerSerializer(serializers.Serializer):
    messageId = serializers.IntegerField()
    role = serializers.CharField(help_text='Always "assistant"')      # not a choice list: that would clash with the other "role" enums in the schema
    text = serializers.CharField()
    createdAt = serializers.DateTimeField()


class ChatbotSendDataSerializer(serializers.Serializer):
    conversationId = serializers.IntegerField()
    userMessage = ChatbotUserMessageSerializer()
    message = ChatbotAnswerSerializer()


class ChatbotSendResponseSerializer(serializers.Serializer):
    data = ChatbotSendDataSerializer()
