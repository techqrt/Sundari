from django.contrib import admin
from unfold.admin import ModelAdmin

from sunndari_apps.chatbot.models import ChatbotFaq


@admin.register(ChatbotFaq)
class ChatbotFaqAdmin(ModelAdmin):
    """What the AI assistant may say about how Sundari works. A new entry is a draft: tick Active only after reading it. The
    assistant uses active entries only, and says it does not know when there is none. (Conversations are private and are
    deliberately not shown in the admin.)"""

    list_display = ('faq_id', 'audience', 'topic', 'title', 'is_active', 'sort_order', 'updated_at')
    list_filter = ('audience', 'is_active')
    search_fields = ('topic', 'title', 'answer')
    ordering = ('audience', 'sort_order', 'topic')
    readonly_fields = ('updated_at',)
    actions = ('activate_selected', 'deactivate_selected')

    @admin.action(description='Switch on the selected entries (the assistant may use them)', permissions=['change'])
    def activate_selected(self, request, queryset):
        self._set_active(request, queryset, True)

    @admin.action(description='Switch off the selected entries', permissions=['change'])
    def deactivate_selected(self, request, queryset):
        self._set_active(request, queryset, False)

    def _set_active(self, request, queryset, active: bool) -> None:
        changed = 0
        for entry in queryset.exclude(is_active=active):
            entry.is_active = active
            entry.save()
            self.log_change(request, entry, 'Switched on' if active else 'Switched off')
            changed += 1
        self.message_user(request, f'{changed} FAQ entr{"y" if changed == 1 else "ies"} switched {"on" if active else "off"}.')
