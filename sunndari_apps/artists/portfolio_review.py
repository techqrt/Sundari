"""An admin's review decision on portfolio items: the one piece of code behind the "Approve / Reject selected" actions of the portfolio admin
and the Approve / Reject buttons of the Centralized Approval Management page, so both always behave the same.

Items already in the requested state are left alone, so a repeat changes nothing. A video still being processed (or that failed) cannot be
watched, so it cannot be approved: it would go public unseen once processed. The artist is not notified and no file is touched."""
from dataclasses import dataclass, field
from typing import Callable

from django.db import transaction

from sunndari_apps.artists.models import Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus


@dataclass
class PortfolioReview:
    changed: list = field(default_factory=list)
    already: int = 0
    unready: list = field(default_factory=list)
    missing_status: bool = False


def review_portfolio_items(items: list, name: str, log: Callable = None) -> PortfolioReview:
    """Sets every item to the approval status `name` ('approved' or 'rejected'), in one transaction. `log(item, message)` is called for each
    item that changed (the admin history entry)."""
    status = ApprovalStatus.objects.filter(name=name).first()
    if status is None:
        return PortfolioReview(missing_status=True)
    changed = [item for item in items if item.approval_status_id != status.status_id]
    unready = [item for item in changed if name == 'approved' and item.processing_status != 'ready']
    changed = [item for item in changed if item not in unready]
    with transaction.atomic():
        for item in changed:
            Portfolio.set_approval(item.portfolio_id, status.status_id)
            if log:
                log(item, f'Portfolio item {name}')
    return PortfolioReview(changed=changed, already=len(items) - len(changed) - len(unready), unready=unready)
