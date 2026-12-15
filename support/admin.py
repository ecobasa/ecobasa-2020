from django.contrib import admin

from . import emails, payments
from .models import Donation, RegularDonation, Supporter


class DonationInline(admin.TabularInline):
    model = Donation
    extra = 1
    fields = ["received_on", "amount", "note", "stripe_id"]
    readonly_fields = ["stripe_id"]


class RegularDonationInline(admin.TabularInline):
    model = RegularDonation
    extra = 0
    fields = ["amount", "interval", "created_at", "confirmed_at", "cancelled_at"]
    readonly_fields = ["created_at", "confirmed_at", "cancelled_at"]
    can_delete = False
    show_change_link = True


@admin.register(Supporter)
class SupporterAdmin(admin.ModelAdmin):
    list_display = ["name", "email", "regular", "created_at"]
    search_fields = ["name", "email"]
    readonly_fields = ["created_at", "language", "user", "stripe_customer"]
    exclude = ["token"]
    inlines = [RegularDonationInline, DonationInline]

    @admin.display(boolean=True)
    def regular(self, supporter):
        return supporter.regular_donations.active().exists()


class StatusFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return [("active", "Active"), ("unconfirmed", "Not paid yet"), ("cancelled", "Cancelled")]

    def queryset(self, request, queryset):
        return {
            "active": queryset.active(),
            "unconfirmed": queryset.filter(confirmed_at=None),
            "cancelled": queryset.filter(cancelled_at__isnull=False),
            None: queryset,
        }[self.value()]


@admin.register(RegularDonation)
class RegularDonationAdmin(admin.ModelAdmin):
    list_display = ["supporter", "amount", "interval", "confirmed_at", "cancelled_at"]
    list_filter = [StatusFilter, "interval"]
    search_fields = ["supporter__name", "supporter__email"]
    readonly_fields = ["supporter", "stripe_subscription", "created_at", "confirmed_at", "cancelled_at"]
    actions = ["cancel"]

    @admin.action(description="End the regular donation (and tell them; also at Stripe)")
    def cancel(self, request, queryset):
        ended = list(queryset.active())
        for regular_donation in ended:
            payments.cancel(regular_donation)
            regular_donation.cancel()
            emails.send_cancelled(regular_donation)
        self.message_user(request, f"Ended {len(ended)}.")


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ["received_on", "supporter", "amount"]
    date_hierarchy = "received_on"
    search_fields = ["supporter__name", "supporter__email", "note"]
    autocomplete_fields = ["supporter"]
