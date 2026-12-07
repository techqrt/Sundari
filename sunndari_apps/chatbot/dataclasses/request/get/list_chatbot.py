from dataclasses import dataclass


@dataclass
class ListConversationsRequest:
    page_num: int
    limit: int
    user_id: int = None
    present_url: str = None


@dataclass
class ListMessagesRequest:
    conversation_id: int
    page_num: int
    limit: int
    sort_order: str
    user_id: int = None
    present_url: str = None
