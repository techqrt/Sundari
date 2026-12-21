from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.chatbot.serializers.request.create.send_message import SendMessageSerializer
from sunndari_apps.chatbot.serializers.request.delete.delete_conversation import DeleteConversationSerializer
from sunndari_apps.chatbot.serializers.request.get.list_chatbot import ListConversationsSerializer, ListMessagesSerializer
from sunndari_apps.chatbot.serializers.response.create.send_message import ChatbotSendResponseSerializer
from sunndari_apps.chatbot.serializers.response.get_all.list_chatbot import ChatbotConversationsResponseGetAllSerializer, ChatbotMessagesResponseGetAllSerializer
from sunndari_apps.chatbot.views.send_message import ChatbotView
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.throttles import ChatbotRateThrottle, UserRateThrottle


class CustomerChatbotController:

    @extend_schema(
        description=(
            'Send a message to the Sundari assistant (customer app) and get its answer. Omit conversation_id to start a new '
            'conversation; send the returned one to continue it (earlier messages of it are remembered). Send a client_message_id '
            '(any unique text, e.g. a UUID) with every message: sending the same one again returns the answer already given instead of asking again. '
            'The assistant answers in the language of the message. '
            'Send current_city (optional) with every message: the city the customer selected in the app, or the one their phone\'s location resolved to. It is what "my city" and "near me" will mean; it is not remembered between messages, and a value that is not a plain city name is ignored. Without it the customer\'s default saved address city is used. '
            'The assistant can look things up for the signed-in person only and never changes anything: artists, packages, portfolios, availability, the customer\'s own bookings and approved how-it-works answers. Alongside its text it may return cards and actions built by the server (see the response). A price in the text is checked by the server against what the lookups returned; otherwise the text is replaced by a short apology. '
            '503 when the assistant is switched off, busy or out of budget (the message says which to show), '
            '429 at the daily or per-minute limit, 409 while the same client_message_id is still being answered.'
        ),
        request=SendMessageSerializer,
        responses=SwaggerPage.response(response=ChatbotSendResponseSerializer),
        tags=['Customers - Assistant'],
    )
    @api_view(['POST'])
    @permission_classes([IsAuthenticated])
    @throttle_classes([UserRateThrottle, ChatbotRateThrottle])
    @SerializerValidations(serializer=SendMessageSerializer).validate
    def send_message(request: Request) -> Response:
        request.params.present_url = request.build_absolute_uri()     # the validator only sets it for GET; card photo links need the host
        return ChatbotView().send_extract(params=request.params, role='customer')

    @extend_schema(
        description='Your conversations with the assistant, most recently used first (paginated). Conversations are kept for 30 days after their last message.',
        parameters=ListConversationsSerializer.get_parameters(),
        responses=SwaggerPage.response(response=ChatbotConversationsResponseGetAllSerializer),
        tags=['Customers - Assistant'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=ListConversationsSerializer).validate
    def get_all_conversations(request: Request) -> Response:
        return ChatbotView().conversations_extract(params=request.params, role='customer')

    @extend_schema(
        description=(
            'The messages of one of your conversations (paginated; sort_order=desc gives the newest first). A question of yours '
            'that could not be answered has status "failed": offer a retry by sending it again with the same client_message_id.'
        ),
        parameters=ListMessagesSerializer.get_parameters(),
        responses=SwaggerPage.response(response=ChatbotMessagesResponseGetAllSerializer),
        tags=['Customers - Assistant'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=ListMessagesSerializer).validate
    def get_all_messages(request: Request) -> Response:
        return ChatbotView().messages_extract(params=request.params, role='customer')

    @extend_schema(
        description='Delete one of your conversations and all its messages. This cannot be undone and does not give back any of your daily message allowance.',
        parameters=DeleteConversationSerializer.get_parameters(),
        responses=SwaggerPage.response(description='Conversation deleted successfully'),
        tags=['Customers - Assistant'],
    )
    @api_view(['DELETE'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=DeleteConversationSerializer).validate
    def delete_conversation(request: Request) -> Response:
        return ChatbotView().delete_extract(params=request.params, role='customer')
