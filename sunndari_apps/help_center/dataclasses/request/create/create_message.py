from dataclasses import dataclass


@dataclass
class CreateMessageRequest:
    content: str
    subject: str = None
    ticket_id: int = None
