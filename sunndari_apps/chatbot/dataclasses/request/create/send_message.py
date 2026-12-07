from dataclasses import dataclass


@dataclass
class SendMessageRequest:
    message: str
    conversation_id: int = None
    user_id: int = None
    present_url: str = None
