"""Test helper: what an admin's review does to portfolio items. Customers only ever see approved ones."""
from sunndari_apps.artists.models import Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus


def approve_portfolio(**lookups) -> None:
    approved, _ = ApprovalStatus.objects.get_or_create(name='approved', defaults={'description': 'Approved'})
    Portfolio.objects.filter(**lookups).update(approval_status=approved)
