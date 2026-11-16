import dataclasses


@dataclasses.dataclass
class UploadCompletionProofRequest:
    booking_id: int = None
    user_id: int = None
    present_url: str = None
