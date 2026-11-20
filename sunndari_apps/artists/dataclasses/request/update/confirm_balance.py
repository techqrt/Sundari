from dataclasses import dataclass


@dataclass
class ConfirmBalanceRequest:
    booking_id: int
    received: bool
