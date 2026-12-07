from django.urls import path
from sunndari_apps.chatbot.controllers.artist import ArtistChatbotController

urlpatterns = [
    path('messages/send/', ArtistChatbotController.send_message, name='artist_chatbot_send_message'),
]
