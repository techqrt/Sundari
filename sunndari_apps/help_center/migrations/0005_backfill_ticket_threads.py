from django.db import migrations

THREAD_STATUS = {'open': 'open', 'in_progress': 'running', 'resolved': 'running', 'closed': 'closed'}


def give_every_ticket_a_thread(apps, schema_editor):
    """Each ticket that has no thread yet gets one, holding what the user wrote as its first message at the time they wrote it. Nothing
    is invented: an old resolution note stays on the ticket (the admin who wrote it is not known), and the running chats are not touched.
    Safe to run again: a ticket that already has a thread is skipped."""
    Ticket = apps.get_model('help_center', 'SupportTicket')
    Conversation = apps.get_model('help_center', 'SupportConversation')
    Message = apps.get_model('help_center', 'SupportMessage')
    for ticket in Ticket.objects.filter(conversation__isnull=True).iterator():
        conversation = Conversation.objects.create(
            customer_id=ticket.user_id, ticket_id=ticket.pk, subject=ticket.subject[:150], status=THREAD_STATUS[ticket.status],
            created_at=ticket.created_at, closed_at=ticket.updated_at if ticket.status == 'closed' else None,
        )
        Message.objects.create(conversation_id=conversation.pk, sender_id=ticket.user_id, content=ticket.description, created_at=ticket.created_at)


class Migration(migrations.Migration):
    dependencies = [('help_center', '0004_ticket_conversation_link')]

    # Going back removes only the link column (0004). The threads and their messages stay as plain conversations: undoing this step must
    # never delete what people wrote, so it does nothing.
    operations = [migrations.RunPython(give_every_ticket_a_thread, migrations.RunPython.noop)]
