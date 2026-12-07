from django.urls import path
from sunndari_apps.chatbot.controllers.customer import CustomerChatbotController

urlpatterns = [
    path('messages/send/', CustomerChatbotController.send_message, name='customer_chatbot_send_message'),
]
