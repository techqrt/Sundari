from rest_framework import status
from rest_framework.response import Response

from sunndari.constants import Constants
from sunndari_apps.authentication.models import User
from sunndari_apps.chatbot.service import ChatbotRefused, ChatbotService
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils


class ChatbotView:
    """One engine for both apps: `role` says which app's endpoint was called, and the signed-in user must really be that
    role. The answer is not run through the response serializer (Common's handler would also try to read a refusal as an
    answer); the serializer in the controller documents it."""

    @Common().exception_handler
    def send_extract(self, params, role: str):
        if not User.objects.filter(user_id=params.user_id, role=role, is_active=True).exists():
            raise ValueError(Constants.user_not_found)
        try:
            done = ChatbotService.send(params.user_id, role, params.message, params.conversation_id)
        except ChatbotRefused as refused:
            return Response(status=refused.status, data=Utils.error_response_data(message=refused.message, error=[refused.message]))
        asked, answer = done['asked'], done['answer']
        data = {
            'conversationId': done['conversation_id'],
            'userMessage': {'messageId': asked.message_id, 'text': asked.text, 'createdAt': asked.created_at},
            'message': {'messageId': answer.message_id, 'role': 'assistant', 'text': answer.text, 'createdAt': answer.created_at},
        }
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=data))
