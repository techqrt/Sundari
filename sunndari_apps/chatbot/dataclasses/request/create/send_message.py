from dataclasses import dataclass


@dataclass
class SendMessageRequest:
    message: str
    conversation_id: int = None
    client_message_id: str = None
    current_city: str = None
    user_id: int = None
    present_url: str = None
