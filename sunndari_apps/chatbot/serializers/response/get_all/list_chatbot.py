from rest_framework import serializers


class ChatbotConversationItemSerializer(serializers.Serializer):
    conversationId = serializers.IntegerField()
    title = serializers.CharField(allow_blank=True)
    messageCount = serializers.IntegerField()
    createdAt = serializers.DateTimeField()
    updatedAt = serializers.DateTimeField()


class ChatbotConversationsPageSerializer(serializers.Serializer):
    data = serializers.ListField(child=ChatbotConversationItemSerializer())
    presentPage = serializers.IntegerField()
    totalPage = serializers.IntegerField()


class ChatbotConversationsResponseGetAllSerializer(serializers.Serializer):
    data = ChatbotConversationsPageSerializer()


class ChatbotMessageItemSerializer(serializers.Serializer):
    messageId = serializers.IntegerField()
    role = serializers.CharField(help_text='"user" or "assistant"')
    text = serializers.CharField()
    status = serializers.CharField(help_text='"ok", or for a question of yours: "pending" (being answered) or "failed" (offer a retry)')
    createdAt = serializers.DateTimeField()
    cards = serializers.ListField(child=serializers.DictField(), help_text='Assistant messages only; see the send endpoint')
    actions = serializers.ListField(child=serializers.DictField())


class ChatbotMessagesPageSerializer(serializers.Serializer):
    data = serializers.ListField(child=ChatbotMessageItemSerializer())
    presentPage = serializers.IntegerField()
    totalPage = serializers.IntegerField()


class ChatbotMessagesResponseGetAllSerializer(serializers.Serializer):
    data = ChatbotMessagesPageSerializer()
