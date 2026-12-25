"""Support tickets with a conversation: every ticket has its own thread (reusing SupportConversation / SupportMessage), the customer or artist
and an admin write in it, the admin reads and replies in Django Admin, and the running help-center chat stays separate."""
import importlib
from datetime import timedelta
from io import StringIO

from django.apps import apps as global_apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sunndari_apps.authentication.models import User
from sunndari_apps.help_center.models import SupportConversation, SupportMessage, SupportTicket
from sunndari_apps.notifications.models import Notification
from tests.test_customers import make_artist, make_customer
from tests.test_help_center import make_admin

CREATE = '/help_center/tickets/create/'
GET_ALL = '/help_center/tickets/get_all/'
GET = '/help_center/tickets/get/'
MSG_CREATE = '/help_center/messages/create/'
MSG_ALL = '/help_center/messages/get_all/'
ARTIST_MSG_CREATE = '/help_center/artist/messages/create/'


class Base(TestCase):
    def setUp(self):
        self.client_c, self.customer = make_customer(phone_number='+919600000001')
        self.client_o, self.other = make_customer(phone_number='+919600000002')
        self.client_a, self.artist, _ = make_artist(phone_number='+919600000003')
        self.api_admin_client, self.app_admin = make_admin(phone_number='+919600000004', name='Asha Admin')
        User.objects.filter(pk=self.app_admin.pk).update(email='asha@sundari.test')
        self.staff = get_user_model().objects.create_superuser(username='asha', email='asha@sundari.test', password='x')
        self.client.force_login(self.staff)

    def ticket_via_api(self, client=None, **extra):
        payload = {'issue_type': 'payment', 'subject': 'Charged twice', 'description': 'I was charged two times', **extra}
        resp = (client or self.client_c).post(CREATE, payload, format='multipart')
        self.assertEqual(resp.status_code, 201, resp.content)
        return SupportTicket.objects.get(pk=resp.data['data']['ticket_id'])

    def thread(self, ticket):
        return SupportConversation.objects.get(ticket=ticket)

    def texts(self, ticket):
        return list(SupportMessage.objects.filter(conversation__ticket=ticket).order_by('message_id').values_list('content', flat=True))

    def reply_url(self, ticket):
        return reverse('admin:help_center_supportticket_reply', args=[ticket.pk])


class CreationTest(Base):

    def test_a_new_ticket_gets_its_own_thread_starting_with_what_the_user_wrote(self):
        ticket = self.ticket_via_api()
        conversation = self.thread(ticket)
        self.assertEqual((conversation.customer_id, conversation.subject, conversation.status), (self.customer.user_id, 'Charged twice', 'open'))
        message = SupportMessage.objects.get(conversation=conversation)
        self.assertEqual((message.sender_id, message.content), (self.customer.user_id, 'I was charged two times'))

    def test_the_create_response_is_unchanged(self):
        resp = self.client_c.post(CREATE, {'issue_type': 'other', 'subject': 's', 'description': 'd'}, format='multipart')
        self.assertEqual(list(resp.data['data']), ['ticket_id'])

    def test_admins_are_told_when_a_customer_or_an_artist_raises_a_ticket(self):
        self.ticket_via_api()
        self.ticket_via_api(client=self.client_a, subject='App crash')
        kinds = set(Notification.objects.filter(user_id=self.app_admin.user_id).values_list('type', flat=True))
        self.assertIn('help_center_customer_message', kinds)
        self.assertIn('help_center_artist_message', kinds)

    def test_ticket_responses_carry_the_conversation_id_and_nothing_else_changed(self):
        ticket = self.ticket_via_api()
        one = self.client_c.get(GET, {'ticket_id': ticket.ticket_id}).data['data']
        listed = self.client_c.get(GET_ALL).data['data']['data'][0]
        self.assertEqual(one['conversationId'], self.thread(ticket).conversation_id)
        self.assertEqual(listed['conversationId'], one['conversationId'])
        for key in ('ticketId', 'issueType', 'subject', 'description', 'bookingId', 'status', 'resolutionNote', 'attachments', 'createdAt', 'updatedAt'):
            self.assertIn(key, one)

    def test_a_ticket_without_a_thread_reports_none(self):
        ticket = SupportTicket.objects.create(user=self.customer, issue_type='other', subject='old', description='old text')
        self.assertIsNone(self.client_c.get(GET, {'ticket_id': ticket.ticket_id}).data['data']['conversationId'])


class FollowUpTest(Base):

    def send(self, ticket_id, text='a follow-up', client=None, url=MSG_CREATE):
        return (client or self.client_c).post(url, {'content': text, 'ticket_id': ticket_id}, format='json')

    def test_a_follow_up_lands_in_the_ticket_thread_and_not_in_the_running_chat(self):
        ticket = self.ticket_via_api()
        resp = self.send(ticket.ticket_id)
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(self.texts(ticket), ['I was charged two times', 'a follow-up'])
        self.assertFalse(SupportConversation.objects.filter(customer=self.customer, ticket__isnull=True).exists())

    def test_the_owner_reads_the_thread_with_the_existing_messages_call(self):
        ticket = self.ticket_via_api()
        self.send(ticket.ticket_id)
        resp = self.client_c.get(MSG_ALL, {'conversation_id': self.thread(ticket).conversation_id})
        self.assertEqual([m['content'] for m in resp.data['data']['data']], ['I was charged two times', 'a follow-up'])
        self.assertEqual(self.client_o.get(MSG_ALL, {'conversation_id': self.thread(ticket).conversation_id}).status_code, 400)

    def test_two_tickets_of_one_customer_stay_two_conversations(self):
        first, second = self.ticket_via_api(), self.ticket_via_api(subject='Second issue', description='second text')
        self.send(first.ticket_id, 'for the first')
        self.send(second.ticket_id, 'for the second')
        self.assertEqual(self.texts(first), ['I was charged two times', 'for the first'])
        self.assertEqual(self.texts(second), ['second text', 'for the second'])
        self.assertNotEqual(self.thread(first).pk, self.thread(second).pk)

    def test_someone_elses_or_a_missing_ticket_is_refused_and_nothing_is_written(self):
        ticket = self.ticket_via_api()
        before = SupportMessage.objects.count()
        for client, ticket_id in ((self.client_o, ticket.ticket_id), (self.client_c, 999999)):
            self.assertEqual(self.send(ticket_id, client=client).status_code, 400)
        self.assertEqual(SupportMessage.objects.count(), before)

    def test_a_closed_ticket_takes_no_message(self):
        ticket = self.ticket_via_api()
        self.client_c.put('/help_center/tickets/close/', {'ticket_id': ticket.ticket_id}, format='json')
        self.assertEqual(self.thread(ticket).status, 'closed')
        resp = self.send(ticket.ticket_id)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.texts(ticket), ['I was charged two times'])

    def test_a_follow_up_on_a_resolved_ticket_opens_it_again(self):
        ticket = self.ticket_via_api()
        self.api_admin_client.put('/help_center/admin/tickets/update_status/', {'ticket_id': ticket.ticket_id, 'status': 'resolved', 'resolution_note': 'Refunded'}, format='json')
        self.assertEqual(SupportTicket.objects.get(pk=ticket.pk).status, 'resolved')
        self.assertEqual(self.send(ticket.ticket_id, 'it is still not fixed').status_code, 201)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.resolution_note), ('open', 'Refunded'))
        self.assertEqual(self.thread(ticket).status, 'open')

    def test_a_follow_up_on_a_ticket_in_progress_leaves_it_in_progress(self):
        ticket = self.ticket_via_api()
        SupportTicket.objects.filter(pk=ticket.pk).update(status='in_progress')
        self.send(ticket.ticket_id)
        self.assertEqual(SupportTicket.objects.get(pk=ticket.pk).status, 'in_progress')

    def test_admins_hear_about_the_follow_up(self):
        ticket = self.ticket_via_api()
        Notification.objects.all().delete()
        self.send(ticket.ticket_id, 'please look again')
        note = Notification.objects.get(user_id=self.app_admin.user_id, type='help_center_customer_message')
        self.assertIn('please look again', note.message)

    def test_an_artist_uses_the_artist_route_for_their_own_ticket_only(self):
        mine = self.ticket_via_api(client=self.client_a, subject='App crash')
        theirs = self.ticket_via_api()
        self.assertEqual(self.send(mine.ticket_id, client=self.client_a, url=ARTIST_MSG_CREATE).status_code, 201)
        self.assertEqual(self.send(theirs.ticket_id, client=self.client_a, url=ARTIST_MSG_CREATE).status_code, 400)
        self.assertEqual(self.texts(mine)[-1], 'a follow-up')
        self.assertEqual(self.texts(theirs), ['I was charged two times'])

    def test_empty_and_too_long_messages_are_refused(self):
        ticket = self.ticket_via_api()
        self.assertEqual(self.send(ticket.ticket_id, '   ').status_code, 400)
        self.assertEqual(self.send(ticket.ticket_id, 'x' * 2001).status_code, 400)
        self.assertEqual(self.texts(ticket), ['I was charged two times'])

    def test_without_a_ticket_id_the_message_goes_to_the_running_chat_exactly_as_before(self):
        ticket = self.ticket_via_api()
        resp = self.client_c.post(MSG_CREATE, {'content': 'general question'}, format='json')
        self.assertEqual(resp.status_code, 201)
        chat = SupportConversation.objects.get(customer=self.customer, ticket__isnull=True)
        self.assertEqual(list(SupportMessage.objects.filter(conversation=chat).values_list('content', flat=True)), ['general question'])
        self.assertEqual(self.texts(ticket), ['I was charged two times'])


class TheRunningChatStaysSeparateTest(Base):

    def test_a_ticket_is_not_the_customers_open_conversation(self):
        self.ticket_via_api()
        resp = self.client_c.get('/help_center/conversation/get/')
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.data['data'])

    def test_the_admin_chat_list_shows_running_chats_and_not_ticket_threads(self):
        self.ticket_via_api()
        self.client_o.post(MSG_CREATE, {'content': 'hello'}, format='json')
        listed = self.api_admin_client.get('/help_center/admin/conversations/get_all/').data['data']['data']
        self.assertEqual([c['customerId'] for c in listed], [self.other.user_id])

    def test_the_existing_chat_admin_api_can_still_reply_into_a_ticket_thread(self):
        ticket = self.ticket_via_api()
        resp = self.api_admin_client.post('/help_center/admin/messages/create/', {'conversation_id': self.thread(ticket).conversation_id, 'content': 'on it'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(SupportTicket.objects.get(pk=ticket.pk).status, 'in_progress')


class StatusFollowsTheTicketTest(Base):

    def test_the_admin_api_status_updates_move_the_thread_and_closed_stays_closed(self):
        ticket = self.ticket_via_api()
        put = lambda status: self.api_admin_client.put('/help_center/admin/tickets/update_status/', {'ticket_id': ticket.ticket_id, 'status': status}, format='json')
        put('in_progress')
        self.assertEqual(self.thread(ticket).status, 'running')
        put('closed')
        conversation = self.thread(ticket)
        self.assertEqual(conversation.status, 'closed')
        self.assertIsNotNone(conversation.closed_at)


class DjangoAdminReplyTest(Base):

    def change_url(self, ticket):
        return reverse('admin:help_center_supportticket_change', args=[ticket.pk])

    def test_the_ticket_page_shows_the_whole_thread_in_order_with_who_wrote_each_and_a_reply_box(self):
        ticket = self.ticket_via_api()
        self.client_c.post(MSG_CREATE, {'content': 'second message', 'ticket_id': ticket.ticket_id}, format='json')
        self.api_admin_client.post('/help_center/admin/messages/create/', {'conversation_id': self.thread(ticket).conversation_id, 'content': 'admin answer'}, format='json')
        page = self.client.get(self.change_url(ticket)).content.decode()
        self.assertLess(page.index('I was charged two times'), page.index('second message'))
        self.assertLess(page.index('second message'), page.index('admin answer'))
        self.assertIn('Asha Admin', page)
        self.assertIn(self.customer.name, page)
        self.assertIn(self.reply_url(ticket), page)
        self.assertIn('Send reply', page)

    def test_a_reply_is_a_new_message_that_moves_the_ticket_on_and_tells_the_customer(self):
        ticket = self.ticket_via_api()
        original = SupportMessage.objects.get(conversation__ticket=ticket)
        resp = self.client.post(self.reply_url(ticket), {'content': 'We have refunded you.'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.texts(ticket), ['I was charged two times', 'We have refunded you.'])
        reply = SupportMessage.objects.filter(conversation__ticket=ticket).order_by('message_id').last()
        self.assertEqual((reply.sender_id, reply.conversation_id), (self.app_admin.user_id, self.thread(ticket).conversation_id))
        original.refresh_from_db()
        self.assertEqual(original.content, 'I was charged two times')                     # never overwritten
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'in_progress')
        self.assertEqual(self.thread(ticket).status, 'running')
        self.assertTrue(Notification.objects.filter(user_id=self.customer.user_id, type='help_center_admin_reply', message__startswith='We have refunded').exists())

    def test_the_customer_sees_the_admin_reply_through_the_existing_call(self):
        ticket = self.ticket_via_api()
        self.client.post(self.reply_url(ticket), {'content': 'Looking into it'})
        resp = self.client_c.get(MSG_ALL, {'conversation_id': self.thread(ticket).conversation_id})
        self.assertEqual([m['content'] for m in resp.data['data']['data']], ['I was charged two times', 'Looking into it'])

    def test_a_closed_ticket_shows_no_reply_box_and_refuses_a_reply(self):
        ticket = self.ticket_via_api()
        SupportTicket.objects.filter(pk=ticket.pk).update(status='closed')
        self.thread(ticket).__class__.objects.filter(ticket=ticket).update(status='closed')
        page = self.client.get(self.change_url(ticket)).content.decode()
        self.assertNotIn('Send reply', page)
        self.client.post(self.reply_url(ticket), {'content': 'too late'})
        self.assertEqual(self.texts(ticket), ['I was charged two times'])

    def test_empty_and_too_long_replies_are_refused(self):
        ticket = self.ticket_via_api()
        self.client.post(self.reply_url(ticket), {'content': '   '})
        self.client.post(self.reply_url(ticket), {'content': 'x' * 2001})
        self.assertEqual(self.texts(ticket), ['I was charged two times'])

    def test_a_reply_under_the_wrong_name_is_never_sent(self):
        ticket = self.ticket_via_api()
        make_admin(phone_number='+919600000009', name='Second Admin')                      # two admins now
        other_staff = get_user_model().objects.create_superuser(username='nobody', email='nobody@x.test', password='x')
        self.client.force_login(other_staff)
        self.client.post(self.reply_url(ticket), {'content': 'who am I'})
        self.assertEqual(self.texts(ticket), ['I was charged two times'])

    def test_a_staff_member_with_no_matching_email_writes_as_the_only_admin(self):
        ticket = self.ticket_via_api()
        other_staff = get_user_model().objects.create_superuser(username='nobody', email='nobody@x.test', password='x')
        self.client.force_login(other_staff)
        self.client.post(self.reply_url(ticket), {'content': 'sole admin reply'})
        self.assertEqual(SupportMessage.objects.filter(conversation__ticket=ticket).order_by('message_id').last().sender_id, self.app_admin.user_id)

    def test_only_a_logged_in_staff_member_can_reply_and_only_by_post(self):
        ticket = self.ticket_via_api()
        self.client.logout()
        self.assertEqual(self.client.post(self.reply_url(ticket), {'content': 'sneaky'}).status_code, 302)       # to the login page
        self.assertEqual(self.texts(ticket), ['I was charged two times'])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.reply_url(ticket)).status_code, 403)

    def test_the_general_chat_page_can_be_replied_to_too(self):
        self.client_c.post(MSG_CREATE, {'content': 'general question'}, format='json')
        chat = SupportConversation.objects.get(customer=self.customer, ticket__isnull=True)
        page = self.client.get(reverse('admin:help_center_supportconversation_change', args=[chat.pk])).content.decode()
        self.assertIn('general question', page)
        resp = self.client.post(reverse('admin:help_center_supportconversation_reply', args=[chat.pk]), {'content': 'hello back'})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(list(SupportMessage.objects.filter(conversation=chat).order_by('message_id').values_list('content', flat=True)), ['general question', 'hello back'])
        chat.refresh_from_db()
        self.assertEqual(chat.status, 'running')

    def test_changing_the_status_in_django_admin_keeps_the_thread_in_step(self):
        ticket = self.ticket_via_api()
        ticket.status = 'closed'
        ticket.save()
        self.assertEqual(self.thread(ticket).status, 'closed')

    def test_the_support_messages_stay_read_only_in_the_message_admin(self):
        from sunndari_apps.help_center.admin import SupportMessageAdmin
        from django.contrib import admin
        self.assertFalse(admin.site._registry[SupportMessage].has_add_permission(None))
        self.assertIsInstance(admin.site._registry[SupportMessage], SupportMessageAdmin)


class BackfillTest(TestCase):
    migration = importlib.import_module('sunndari_apps.help_center.migrations.0005_backfill_ticket_threads')

    def setUp(self):
        _, self.customer = make_customer(phone_number='+919600000011')
        self.old = timezone.now() - timedelta(days=30)

    def make(self, status='open', note=None):
        ticket = SupportTicket.objects.create(user=self.customer, issue_type='other', subject='Old issue', description='What I wrote', resolution_note=note, status=status)
        SupportTicket.objects.filter(pk=ticket.pk).update(created_at=self.old)
        return SupportTicket.objects.get(pk=ticket.pk)

    def run_backfill(self):
        self.migration.give_every_ticket_a_thread(global_apps, None)

    def test_each_old_ticket_gets_a_thread_with_its_text_as_the_first_message_at_the_original_time(self):
        ticket = self.make()
        self.run_backfill()
        conversation = SupportConversation.objects.get(ticket=ticket)
        message = SupportMessage.objects.get(conversation=conversation)
        self.assertEqual((conversation.customer_id, conversation.subject, conversation.status), (self.customer.user_id, 'Old issue', 'open'))
        self.assertEqual((message.sender_id, message.content, message.created_at), (self.customer.user_id, 'What I wrote', self.old))

    def test_statuses_carry_over_and_an_old_resolution_note_is_left_where_it_is(self):
        resolved, closed = self.make('resolved', 'Refunded on 3 Nov'), self.make('closed')
        self.run_backfill()
        self.assertEqual(SupportConversation.objects.get(ticket=resolved).status, 'running')
        self.assertEqual(SupportConversation.objects.get(ticket=closed).status, 'closed')
        self.assertEqual(SupportMessage.objects.filter(conversation__ticket=resolved).count(), 1)         # no invented admin message
        self.assertEqual(SupportTicket.objects.get(pk=resolved.pk).resolution_note, 'Refunded on 3 Nov')

    def test_running_it_twice_changes_nothing_and_the_running_chat_is_untouched(self):
        chat_client, chat_customer = make_customer(phone_number='+919600000012')
        chat_client.post(MSG_CREATE, {'content': 'a chat'}, format='json')
        self.make()
        self.run_backfill()
        counts = (SupportConversation.objects.count(), SupportMessage.objects.count())
        self.run_backfill()
        self.assertEqual((SupportConversation.objects.count(), SupportMessage.objects.count()), counts)
        chat = SupportConversation.objects.get(customer=chat_customer, ticket__isnull=True)
        self.assertEqual(list(SupportMessage.objects.filter(conversation=chat).values_list('content', flat=True)), ['a chat'])
