from rest_framework import serializers

# What the app may receive besides text. Built by the backend; an app must ignore a type it does not know.
CARDS_HELP = (
    'Things to show under the text, each with a "type": artist_list (items: artistId, name, city, avgRating, totalReviews, startingPrice), '
    'artist_details, package_list (artist, items: packageId, name, price, durationMinutes, makeupType, brands, includes, photoUrl), '
    'portfolio (artist, items: portfolioId, mediaType, caption, fileUrl, posterUrl), comparison, availability (artistId, date, slots), '
    'booking_list (items). Artist app: account_status (the go-live checklist), my_packages, my_portfolio (items with review status and links), my_bookings. '
    'Prices are rupees. Show only types you know.'
)
ACTIONS_HELP = 'Fixed buttons: {type: "open_artist", artistId} or {type: "open_booking", bookingId}. Ignore any other type.'


class ChatbotUserMessageSerializer(serializers.Serializer):
    messageId = serializers.IntegerField()
    text = serializers.CharField()
    createdAt = serializers.DateTimeField()


class ChatbotAnswerSerializer(serializers.Serializer):
    messageId = serializers.IntegerField()
    role = serializers.CharField(help_text='Always "assistant"')      # not a choice list: that would clash with the other "role" enums in the schema
    text = serializers.CharField()
    createdAt = serializers.DateTimeField()
    cards = serializers.ListField(child=serializers.DictField(), help_text=CARDS_HELP)
    actions = serializers.ListField(child=serializers.DictField(), help_text=ACTIONS_HELP)


class ChatbotSendDataSerializer(serializers.Serializer):
    conversationId = serializers.IntegerField()
    userMessage = ChatbotUserMessageSerializer()
    message = ChatbotAnswerSerializer()


class ChatbotSendResponseSerializer(serializers.Serializer):
    data = ChatbotSendDataSerializer()
