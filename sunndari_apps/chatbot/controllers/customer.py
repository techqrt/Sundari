from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.chatbot.serializers.request.create.send_message import SendMessageSerializer
from sunndari_apps.chatbot.serializers.response.create.send_message import ChatbotSendResponseSerializer
from sunndari_apps.chatbot.views.send_message import ChatbotView
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.throttles import ChatbotRateThrottle, UserRateThrottle


class CustomerChatbotController:

    @extend_schema(
        description=(
            'Send a message to the Sundari assistant (customer app) and get its answer. Omit conversation_id to start a new '
            'conversation; send the returned one to continue it. The assistant answers in the language of the message. '
            'In this version it cannot look anything up (artists, prices, bookings): it only gives general answers. '
            '503 when the assistant is switched off, busy or out of budget (the message says which to show), '
            '429 at the daily or per-minute limit.'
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
        return ChatbotView().send_extract(params=request.params, role='customer')
