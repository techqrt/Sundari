import dataclasses


@dataclasses.dataclass
class DeleteAccountRequest:
    target_user_id: int = None
    user_id: int = None
    present_url: str = None
