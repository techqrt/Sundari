from django.contrib import admin, messages
from django.db import transaction
from unfold.admin import ModelAdmin
from sunndari_apps.artists.models import (
    ArtistProfile, ArtistServiceOffering, ArtistLocationPreference,
    Portfolio, PricingPackage, PackageInclusion,
    ArtistAvailabilitySchedule, ArtistAvailabilityBlock,
    ArtistDocument, ArtistPayoutAccount, ArtistSpeciality, ArtistReviewFeedback,
    PackageAddOn, ArtistServiceArea, ArtistSalonAddress, ArtistClientNote, BrandRequest,
    PromoCode, CustomerPromoCode, PromoRedemption, ArtistRegistrationPayment,
)
from sunndari_apps.artists.approval_notice import notify_artist_approved
from sunndari_apps.common.admin_columns import related_column, preview_column
from sunndari_apps.common.admin_private_files import PrivateFileAdminMixin
from sunndari_apps.core.models.approval_status import ApprovalStatus

ARTIST_SEARCH = ('artist__user__name', 'artist__user__phone_number', 'artist__display_name')


@admin.register(ArtistProfile)
class ArtistProfileAdmin(ModelAdmin):
    list_display = (
        'artist_id', 'artist_name', 'phone_number', 'city', 'approval_status', 'portfolio_approval_status',
        'is_accepting_bookings', 'avg_rating', 'created_at',
    )
    list_filter = (
        'approval_status', 'portfolio_approval_status', 'is_accepting_bookings', 'profile_type', 'registration_fee_exempt',
    )
    search_fields = ('user__name', 'user__phone_number', 'user__email', 'display_name', 'city')
    list_select_related = ('user', 'approval_status')
    # The bookings switch and the admin lock are changed only through the rules that guard them (the artist's own
    # switch, and the admin panel's, which needs approval and a settled fee to switch on). Left editable here, one
    # tick could store ON for an unpaid artist, who would then go live by themselves the moment they pay, or clear an
    # admin's switch-off. They are still shown, just not editable. The fee waiver (registration_fee_exempt) stays
    # editable: it is the admin's deliberate way to waive the fee.
    readonly_fields = ('is_accepting_bookings', 'accepting_locked_by_admin')

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Changing the status to Approved here is an approval like the admin panel's: the artist is pushed once, and only when the
        # status really changed (saving an already approved profile again says nothing).
        if change and 'approval_status' in form.changed_data and obj.approval_status and obj.approval_status.name == 'approved':
            notify_artist_approved(obj.artist_id)

    @admin.display(description='Name', ordering='user__name')
    def artist_name(self, obj):
        return obj.user.name

    @admin.display(description='Phone number', ordering='user__phone_number')
    def phone_number(self, obj):
        return obj.user.phone_number


@admin.register(ArtistAvailabilityBlock)
class ArtistAvailabilityBlockAdmin(ModelAdmin):
    list_display = ('block_id', 'artist_name', 'block_date', 'start_time', 'end_time', 'note')
    list_filter = ('block_date',)
    search_fields = ARTIST_SEARCH + ('note',)
    list_select_related = ('artist__user',)
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistAvailabilitySchedule)
class ArtistAvailabilityScheduleAdmin(ModelAdmin):
    list_display = ('schedule_id', 'artist_name', 'day_of_week', 'start_time', 'end_time', 'location_type', 'is_active')
    list_filter = ('day_of_week', 'is_active', 'location_type')
    search_fields = ARTIST_SEARCH
    list_select_related = ('artist__user', 'location_type')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistClientNote)
class ArtistClientNoteAdmin(ModelAdmin):
    list_display = ('note_id', 'artist_name', 'customer_name', 'note_preview', 'updated_at')
    search_fields = ARTIST_SEARCH + ('customer__name', 'customer__phone_number', 'note')
    list_select_related = ('artist__user', 'customer')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
    customer_name = related_column('Customer', 'customer__name', 'customer__phone_number')
    note_preview = preview_column('Note', 'note')


@admin.register(ArtistDocument)
class ArtistDocumentAdmin(PrivateFileAdminMixin, ModelAdmin):
    # The ID number and the file are deliberately not columns: they are personal data, shown only on the edit page.
    list_display = ('document_id', 'artist_name', 'document_type', 'id_type', 'verification_status', 'created_at')
    list_filter = ('verification_status', 'document_type', 'id_type')
    search_fields = ARTIST_SEARCH
    list_select_related = ('artist__user', 'verification_status')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
    private_file_fields = ('file', 'back_file')


@admin.register(ArtistLocationPreference)
class ArtistLocationPreferenceAdmin(ModelAdmin):
    list_display = ('preference_id', 'artist_name', 'location_type')
    list_filter = ('location_type',)
    search_fields = ARTIST_SEARCH
    list_select_related = ('artist__user', 'location_type')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistPayoutAccount)
class ArtistPayoutAccountAdmin(ModelAdmin):
    # Account number, IFSC and UPI id are deliberately not columns.
    list_display = ('payout_account_id', 'artist_name', 'account_holder_name', 'verification_status', 'updated_at')
    list_filter = ('verification_status',)
    search_fields = ARTIST_SEARCH + ('account_holder_name',)
    list_select_related = ('artist__user', 'verification_status')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistReviewFeedback)
class ArtistReviewFeedbackAdmin(ModelAdmin):
    list_display = ('feedback_id', 'artist_name', 'decision', 'reviewed_by', 'message_preview', 'created_at')
    list_filter = ('decision',)
    search_fields = ARTIST_SEARCH + ('message',)
    list_select_related = ('artist__user', 'admin_user')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
    reviewed_by = related_column('Reviewed by', 'admin_user__name', 'admin_user__phone_number', ordering='admin_user__name')
    message_preview = preview_column('Message', 'message')


@admin.register(ArtistServiceArea)
class ArtistServiceAreaAdmin(ModelAdmin):
    list_display = ('area_id', 'artist_name', 'city', 'travel_charge_type', 'charge_amount', 'is_active')
    list_filter = ('travel_charge_type', 'is_active')
    search_fields = ARTIST_SEARCH + ('city',)
    list_select_related = ('artist__user',)
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistSalonAddress)
class ArtistSalonAddressAdmin(ModelAdmin):
    list_display = ('salon_address_id', 'artist_name', 'name', 'city', 'pin_code', 'latitude', 'longitude', 'is_active')
    list_filter = ('is_active',)
    search_fields = ARTIST_SEARCH + ('name', 'city', 'pin_code')
    list_select_related = ('artist__user',)
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistServiceOffering)
class ArtistServiceOfferingAdmin(ModelAdmin):
    list_display = ('offering_id', 'artist_name', 'sub_category', 'custom_price', 'custom_duration_minutes', 'is_active')
    list_filter = ('is_active', 'sub_category__category')
    search_fields = ARTIST_SEARCH + ('sub_category__name',)
    list_select_related = ('artist__user', 'sub_category__category')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(ArtistSpeciality)
class ArtistSpecialityAdmin(ModelAdmin):
    list_display = ('speciality_id', 'artist_name', 'sub_category', 'created_at')
    list_filter = ('sub_category__category',)
    search_fields = ARTIST_SEARCH + ('sub_category__name',)
    list_select_related = ('artist__user', 'sub_category__category')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(BrandRequest)
class BrandRequestAdmin(ModelAdmin):
    list_display = ('request_id', 'artist_name', 'name', 'status', 'decided_at', 'created_at')
    list_filter = ('status',)
    search_fields = ARTIST_SEARCH + ('name',)
    list_select_related = ('artist__user',)
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(PackageAddOn)
class PackageAddOnAdmin(ModelAdmin):
    list_display = ('addon_id', 'name', 'artist_name', 'price', 'duration_minutes', 'is_active')
    list_filter = ('is_active',)
    search_fields = ARTIST_SEARCH + ('name',)
    list_select_related = ('artist__user',)
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


@admin.register(PackageInclusion)
class PackageInclusionAdmin(ModelAdmin):
    list_display = ('inclusion_id', 'package', 'artist_name', 'inclusion_preview', 'order')
    search_fields = ('inclusion_text', 'package__name') + tuple('package__' + f for f in ARTIST_SEARCH)
    list_select_related = ('package__artist__user',)
    artist_name = related_column('Artist', 'package__artist__user__name', 'package__artist__user__phone_number')
    inclusion_preview = preview_column('Inclusion', 'inclusion_text')


@admin.register(Portfolio)
class PortfolioAdmin(PrivateFileAdminMixin, ModelAdmin):
    list_display = (
        'portfolio_id', 'artist_name', 'media_type', 'sub_category', 'approval_status', 'is_work_sample', 'is_active', 'created_at',
    )
    list_filter = ('media_type', 'approval_status', 'is_work_sample', 'is_active')
    search_fields = ARTIST_SEARCH + ('caption', 'sub_category__name')
    list_select_related = ('artist__user', 'sub_category', 'approval_status')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
    actions = ('approve_selected', 'reject_selected')
    private_file_fields = ('original_file',)

    @admin.action(description='Approve selected portfolio items', permissions=['change'])
    def approve_selected(self, request, queryset):
        self._set_approval(request, queryset, 'approved')

    @admin.action(description='Reject selected portfolio items', permissions=['change'])
    def reject_selected(self, request, queryset):
        self._set_approval(request, queryset, 'rejected')

    def _set_approval(self, request, queryset, name: str) -> None:
        """Records the review decision on each selected item and in the admin history. Items already in that state are
        left alone, so a repeated click changes nothing. The artist is not notified and no file is touched."""
        status = ApprovalStatus.objects.filter(name=name).first()
        if status is None:
            self.message_user(request, f"The '{name}' approval status is missing; run the seed_core command.", level=messages.ERROR)
            return
        items = list(queryset)
        changed = [item for item in items if item.approval_status_id != status.status_id]
        # A video still being processed (or that failed) cannot be watched, so it cannot be approved: it would go public
        # unseen once processed.
        unready = [item for item in changed if name == 'approved' and item.processing_status != 'ready']
        changed = [item for item in changed if item not in unready]
        with transaction.atomic():
            for item in changed:
                Portfolio.set_approval(item.portfolio_id, status.status_id)
                self.log_change(request, item, f'Portfolio item {name}')
        message = f'{len(changed)} portfolio item(s) {name}.'
        already = len(items) - len(changed) - len(unready)
        if already:
            message += f' {already} already {name}, left unchanged.'
        if unready:
            message += f' {len(unready)} not ready to be viewed yet, not approved.'
        self.message_user(request, message)


@admin.register(PricingPackage)
class PricingPackageAdmin(ModelAdmin):
    list_display = ('package_id', 'name', 'artist_name', 'sub_category', 'price', 'duration_minutes', 'is_active')
    list_filter = ('is_active', 'sub_category__category')
    search_fields = ARTIST_SEARCH + ('name', 'sub_category__name')
    list_select_related = ('artist__user', 'sub_category__category')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')


class PromoCodeAdminBase(ModelAdmin):
    """The part the Artist and Customer promo-code sections share. Each section shows only its own codes and stamps
    the audience when a code is created; the audience is not editable afterwards, so a code never moves between them."""
    audience = None
    list_filter = ('is_active',)
    search_fields = ('code',)
    readonly_fields = ('created_at', 'updated_at')

    def get_queryset(self, request):
        return super().get_queryset(request).filter(audience=self.audience)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.audience = self.audience
        super().save_model(request, obj, form, change)

    @admin.display(description='Used')
    def used(self, obj):
        return obj.redemptions.filter(status__in=['reserved', 'redeemed']).count()


@admin.register(PromoCode)
class PromoCodeAdmin(PromoCodeAdminBase):
    """Artist promo codes: a discount on the artist registration fee."""
    audience = 'artist'
    list_display = ('promo_id', 'code', 'discount_percent', 'is_active', 'valid_from', 'valid_until', 'max_redemptions', 'used')
    exclude = ('show_in_app',)


@admin.register(CustomerPromoCode)
class CustomerPromoCodeAdmin(PromoCodeAdminBase):
    """Customer promo codes: a discount on a booking payment. 'Show in app' lists the code for customers; a code
    that is not listed still works when it is typed in."""
    audience = 'customer'
    list_display = (
        'promo_id', 'code', 'discount_percent', 'is_active', 'show_in_app', 'valid_from', 'valid_until', 'max_redemptions', 'used',
    )
    list_filter = ('is_active', 'show_in_app')


@admin.register(PromoRedemption)
class PromoRedemptionAdmin(ModelAdmin):
    list_display = ('redemption_id', 'promo', 'artist_name', 'customer_name', 'status', 'discount_amount', 'created_at')
    list_filter = ('status', 'promo__audience')
    search_fields = ('promo__code', 'customer__name', 'customer__phone_number') + ARTIST_SEARCH
    list_select_related = ('promo', 'artist__user', 'customer')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
    customer_name = related_column('Customer', 'customer__name', 'customer__phone_number')


@admin.register(ArtistRegistrationPayment)
class ArtistRegistrationPaymentAdmin(ModelAdmin):
    list_display = (
        'registration_payment_id', 'artist_name', 'fee_amount', 'discount_percent', 'payable_amount',
        'promo', 'status', 'gateway', 'paid_at', 'created_at',
    )
    list_filter = ('status', 'gateway')
    search_fields = ARTIST_SEARCH + ('gateway_order_id', 'gateway_payment_id', 'promo__code')
    list_select_related = ('artist__user', 'promo', 'status')
    artist_name = related_column('Artist', 'artist__user__name', 'artist__user__phone_number')
