from django.core.paginator import Paginator
from rest_framework import status
from rest_framework.response import Response

from sunndari.constants import Constants
from sunndari_apps.authentication.models import User
from sunndari_apps.chatbot.models import ChatbotConversation, ChatbotMessage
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
            done = ChatbotService.send(params.user_id, role, params.message, params.conversation_id, params.client_message_id, params.present_url, params.current_city)
        except ChatbotRefused as refused:
            return Response(status=refused.status, data=Utils.error_response_data(message=refused.message, error=[refused.message]))
        asked, answer = done['asked'], done['answer']
        data = {
            'conversationId': done['conversation_id'],
            'userMessage': {'messageId': asked.message_id, 'text': asked.text, 'createdAt': asked.created_at},
            'message': {'messageId': answer.message_id, 'role': 'assistant', 'text': answer.text, 'createdAt': answer.created_at,
                        'cards': answer.cards, 'actions': answer.actions},
        }
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=data))

    @staticmethod
    def _require_role(user_id: int, role: str) -> None:
        if not User.objects.filter(user_id=user_id, role=role, is_active=True).exists():
            raise ValueError(Constants.user_not_found)

    @staticmethod
    def _page(rows: list, params, make) -> dict:
        pages = Paginator(rows, per_page=params.limit)
        if pages.num_pages < params.page_num:
            raise ValueError('Page limit exceeded!')
        return Utils.add_page_parameter(
            final_data=[make(row) for row in pages.page(params.page_num)], page_num=params.page_num, total_page=pages.num_pages,
            present_url=params.present_url, next_page_required=pages.num_pages != params.page_num,
        )

    @Common().exception_handler
    def conversations_extract(self, params, role: str):
        self._require_role(params.user_id, role)
        data = self._page(ChatbotConversation.list_for_user(params.user_id), params, lambda row: {
            'conversationId': row['conversation_id'], 'title': row['title'], 'messageCount': row['message_count'],
            'createdAt': row['created_at'], 'updatedAt': row['updated_at'],
        })
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=data))

    @Common().exception_handler
    def messages_extract(self, params, role: str):
        self._require_role(params.user_id, role)
        ChatbotService.require_conversation(params.user_id, params.conversation_id)
        data = self._page(ChatbotMessage.list_for_conversation(params.conversation_id, params.sort_order), params, lambda row: {
            'messageId': row['message_id'], 'role': row['role'], 'text': row['text'], 'status': row['status'], 'createdAt': row['created_at'],
            'cards': row['cards'], 'actions': row['actions'],
        })
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=data))

    @Common().exception_handler
    def delete_extract(self, params, role: str):
        self._require_role(params.user_id, role)
        if not ChatbotConversation.delete_owned(params.conversation_id, params.user_id):
            raise ValueError(Constants.chatbot_conversation_not_found)
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message='Conversation deleted successfully'))
