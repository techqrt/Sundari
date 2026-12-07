from django.urls import path
from sunndari_apps.chatbot.controllers.customer import CustomerChatbotController

urlpatterns = [
    path('messages/send/', CustomerChatbotController.send_message, name='customer_chatbot_send_message'),
    path('messages/get_all/', CustomerChatbotController.get_all_messages, name='customer_chatbot_get_all_messages'),
    path('conversations/get_all/', CustomerChatbotController.get_all_conversations, name='customer_chatbot_get_all_conversations'),
    path('conversations/delete/', CustomerChatbotController.delete_conversation, name='customer_chatbot_delete_conversation'),
]
