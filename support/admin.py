from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html

from . import emails, payments
from .models import Donation, DonationReceipt, Membership, Supporter


class DonationInline(admin.TabularInline):
    model = Donation
    extra = 1
    fields = ["received_on", "amount", "kind", "note", "receipt", "stripe_id"]
    readonly_fields = ["receipt", "stripe_id"]


class ReceiptInline(admin.TabularInline):
    model = DonationReceipt
    extra = 0
    fields = ["number", "year", "total", "sent_at", "pdf"]
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="PDF")
    def pdf(self, receipt):
        return _pdf_link(receipt)


def _pdf_link(receipt):
    return format_html('<a href="{}" target="_blank">PDF</a>', reverse("support:receipt_pdf", args=[receipt.pk]))


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    fields = ["amount", "interval", "payment", "applied_at", "confirmed_at", "cancelled_at"]
    readonly_fields = ["payment", "applied_at", "confirmed_at", "cancelled_at"]
    can_delete = False
    show_change_link = True


@admin.register(Supporter)
class SupporterAdmin(admin.ModelAdmin):
    list_display = ["name", "email", "town", "member", "created_at"]
    search_fields = ["name", "email", "town"]
    readonly_fields = ["created_at", "language", "user", "stripe_customer"]
    exclude = ["token"]
    inlines = [MembershipInline, DonationInline, ReceiptInline]

    @admin.display(boolean=True)
    def member(self, supporter):
        return supporter.memberships.active().exists()


class StatusFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return [("active", "Active"), ("unconfirmed", "Not confirmed or not paid yet"), ("cancelled", "Cancelled"),
                ("waiting", "Waiting for our bank details")]

    def queryset(self, request, queryset):
        return {
            "active": queryset.active(),
            "unconfirmed": queryset.filter(confirmed_at=None),
            "cancelled": queryset.filter(cancelled_at__isnull=False),
            "waiting": queryset.active().filter(payment=Membership.PAYMENT_STANDING_ORDER, bank_details_sent_at=None),
            None: queryset,
        }[self.value()]


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ["supporter", "amount", "interval", "payment", "confirmed_at", "cancelled_at"]
    list_filter = [StatusFilter, "payment", "interval"]
    search_fields = ["supporter__name", "supporter__email"]
    readonly_fields = ["supporter", "payment", "stripe_subscription", "applied_at", "confirmed_at",
                       "bank_details_sent_at", "cancelled_at"]
    actions = ["send_bank_details", "cancel"]

    @admin.action(description="Send our bank details to who pays by standing order")
    def send_bank_details(self, request, queryset):
        if not emails.bank_details():
            self.message_user(request, "SUPPORTERS_IBAN is not set yet.", messages.ERROR)
            return
        waiting = queryset.active().filter(payment=Membership.PAYMENT_STANDING_ORDER, bank_details_sent_at=None)
        for membership in waiting:
            emails.send_bank_details(membership)
        self.message_user(request, f"Sent to {len(waiting)}.")

    @admin.action(description="End the membership (and tell them; online also at Stripe)")
    def cancel(self, request, queryset):
        ended = list(queryset.active())
        for membership in ended:
            payments.cancel(membership)
            membership.cancel()
            emails.send_cancelled(membership)
        self.message_user(request, f"Ended {len(ended)}.")


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display = ["received_on", "supporter", "amount", "kind", "receipt"]
    list_filter = ["kind"]
    date_hierarchy = "received_on"
    search_fields = ["supporter__name", "supporter__email", "note"]
    autocomplete_fields = ["supporter"]


@admin.register(DonationReceipt)
class DonationReceiptAdmin(admin.ModelAdmin):
    list_display = ["number", "supporter", "year", "total", "sent_at", "pdf"]
    list_filter = ["year"]
    search_fields = ["number", "supporter__name", "supporter__email"]
    readonly_fields = ["supporter", "year", "number", "total", "created_at", "sent_at"]
    actions = ["send_again"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="PDF")
    def pdf(self, receipt):
        return _pdf_link(receipt)

    @admin.action(description="Send again")
    def send_again(self, request, queryset):
        for receipt in queryset:
            emails.send_receipt(receipt)
        self.message_user(request, f"Sent {queryset.count()}.")
