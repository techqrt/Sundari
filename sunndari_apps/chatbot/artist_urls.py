from django.urls import path
from sunndari_apps.chatbot.controllers.artist import ArtistChatbotController

urlpatterns = [
    path('messages/send/', ArtistChatbotController.send_message, name='artist_chatbot_send_message'),
    path('messages/get_all/', ArtistChatbotController.get_all_messages, name='artist_chatbot_get_all_messages'),
    path('conversations/get_all/', ArtistChatbotController.get_all_conversations, name='artist_chatbot_get_all_conversations'),
    path('conversations/delete/', ArtistChatbotController.delete_conversation, name='artist_chatbot_delete_conversation'),
]
