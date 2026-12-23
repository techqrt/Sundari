"""What a customer or artist submits to support (a chat message, a ticket's text) is a record: it cannot be edited through Django
admin, the model, or any API, while admin replies, the ticket status and the conversation status keep working."""
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sunndari_apps.help_center.admin import SupportMessageAdmin, SupportTicketAdmin, SupportConversationAdmin
from sunndari_apps.help_center.models import SupportConversation, SupportMessage, SupportTicket

from tests.test_customers import make_customer
from tests.test_help_center import make_admin


class SupportReadOnlyBase(TestCase):
    def setUp(self):
        self.customer_client, self.customer = make_customer(phone_number='+919500000001')
        self.admin_client, self.admin_user = make_admin(phone_number='+919500000002')
        self.customer_client.post('/help_center/messages/create/', {'content': 'My payment failed'}, format='json')
        self.conversation = SupportConversation.objects.get(customer_id=self.customer.user_id)
        self.message = SupportMessage.objects.get(conversation=self.conversation)
        self.ticket = SupportTicket.objects.create(
            user=self.customer, issue_type='payment', subject='Refund', description='Charged twice')
        staff = get_user_model().objects.create_superuser(username='root', email='r@x.com', password='x')
        self.client.force_login(staff)


class DjangoAdminTest(SupportReadOnlyBase):

    def test_message_fields_are_all_read_only_and_cannot_be_added_or_deleted(self):
        model_admin = admin.site._registry[SupportMessage]
        self.assertIsInstance(model_admin, SupportMessageAdmin)
        for field in ('conversation', 'sender', 'content', 'created_at'):
            self.assertIn(field, model_admin.readonly_fields)
        self.assertFalse(model_admin.has_add_permission(None))
        self.assertFalse(model_admin.has_delete_permission(None))

    def test_posting_a_changed_message_through_the_admin_does_not_change_it(self):
        url = reverse('admin:help_center_supportmessage_change', args=[self.message.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {'content': 'edited by admin', 'content_changed': 1})
        self.message.refresh_from_db()
        self.assertEqual(self.message.content, 'My payment failed')

    def test_message_cannot_be_deleted_through_the_admin_or_its_bulk_action(self):
        url = reverse('admin:help_center_supportmessage_changelist')
        self.client.post(url, {'action': 'delete_selected', '_selected_action': [self.message.pk], 'post': 'yes'})
        self.assertTrue(SupportMessage.objects.filter(pk=self.message.pk).exists())
        self.assertNotIn('delete_selected', admin.site._registry[SupportMessage].get_actions(self._request()))

    def _request(self):
        from django.test import RequestFactory
        request = RequestFactory().get('/')
        request.user = get_user_model().objects.get(username='root')
        return request

    def test_ticket_text_is_read_only_but_status_and_note_are_editable(self):
        model_admin = admin.site._registry[SupportTicket]
        self.assertIsInstance(model_admin, SupportTicketAdmin)
        for field in ('user', 'issue_type', 'subject', 'description'):
            self.assertIn(field, model_admin.readonly_fields)
        for field in ('status', 'resolution_note'):
            self.assertNotIn(field, model_admin.readonly_fields)

    def test_admin_can_change_ticket_status_and_note_but_not_the_description(self):
        url = reverse('admin:help_center_supportticket_change', args=[self.ticket.pk])
        response = self.client.post(url, {
            'status': 'resolved', 'resolution_note': 'Refunded', 'description': 'tampered', 'subject': 'tampered',
            'attachments-TOTAL_FORMS': 0, 'attachments-INITIAL_FORMS': 0,
        })
        self.assertIn(response.status_code, (200, 302))
        self.ticket.refresh_from_db()
        self.assertEqual((self.ticket.status, self.ticket.resolution_note), ('resolved', 'Refunded'))
        self.assertEqual((self.ticket.description, self.ticket.subject), ('Charged twice', 'Refund'))

    def test_conversation_subject_is_read_only_status_is_not(self):
        model_admin = admin.site._registry[SupportConversation]
        self.assertIsInstance(model_admin, SupportConversationAdmin)
        self.assertIn('subject', model_admin.readonly_fields)
        self.assertNotIn('status', model_admin.readonly_fields)


class ModelGuardTest(SupportReadOnlyBase):

    def test_saving_a_changed_message_is_refused(self):
        self.message.content = 'rewritten'
        with self.assertRaises(ValueError):
            self.message.save()
        self.assertEqual(SupportMessage.objects.get(pk=self.message.pk).content, 'My payment failed')

    def test_saving_a_message_unchanged_still_works(self):
        self.message.save()

    def test_saving_a_changed_ticket_description_is_refused(self):
        self.ticket.description = 'rewritten'
        with self.assertRaises(ValueError):
            self.ticket.save()
        self.assertEqual(SupportTicket.objects.get(pk=self.ticket.pk).description, 'Charged twice')

    def test_ticket_status_and_note_can_still_be_saved(self):
        self.ticket.status = 'in_progress'
        self.ticket.resolution_note = 'Looking'
        self.ticket.save()
        self.assertEqual(SupportTicket.objects.get(pk=self.ticket.pk).status, 'in_progress')


class SupportStillWorksTest(SupportReadOnlyBase):

    def test_admin_reply_leaves_the_customer_message_unchanged_and_opens_the_conversation(self):
        response = self.admin_client.post(
            '/help_center/admin/messages/create/',
            {'conversation_id': self.conversation.conversation_id, 'content': 'We are checking'}, format='json')
        self.assertEqual(response.status_code, 201)
        self.message.refresh_from_db()
        self.assertEqual(self.message.content, 'My payment failed')
        self.assertEqual(SupportMessage.objects.filter(conversation=self.conversation).count(), 2)
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.status, 'running')

    def test_admin_can_close_the_conversation_and_history_stays(self):
        response = self.admin_client.post(
            f'/help_center/admin/conversation/close/?conversation_id={self.conversation.conversation_id}')
        self.assertIn(response.status_code, (200, 201))
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.status, 'closed')
        self.assertTrue(SupportMessage.objects.filter(pk=self.message.pk).exists())

    def test_admin_ticket_status_update_through_the_api_keeps_the_description(self):
        response = self.admin_client.put('/help_center/admin/tickets/update_status/', {
            'ticket_id': self.ticket.ticket_id, 'status': 'resolved', 'resolution_note': 'Done'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.ticket.refresh_from_db()
        self.assertEqual((self.ticket.status, self.ticket.description), ('resolved', 'Charged twice'))

    def test_a_customer_cannot_change_a_message_through_any_endpoint(self):
        for method in ('put', 'patch', 'delete'):
            response = getattr(self.customer_client, method)(
                f'/help_center/messages/create/', {'content': 'x'}, format='json')
            self.assertIn(response.status_code, (404, 405))
        self.message.refresh_from_db()
        self.assertEqual(self.message.content, 'My payment failed')
