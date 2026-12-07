from dataclasses import dataclass


@dataclass
class DeleteConversationRequest:
    conversation_id: int
    user_id: int = None
    present_url: str = None
