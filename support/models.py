import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# Who never paid is forgotten after this
UNCONFIRMED_KEEP = timedelta(days=7)
MIN_AMOUNT = Decimal("1.00")


def new_token():
    return secrets.token_urlsafe(24)


class Supporter(models.Model):
    """Who gives to ecobasa: once, regularly, or both. Donations hang on them; the links in
    their emails go by `token`."""

    name = models.CharField(_("First and last name"), max_length=100)
    email = models.EmailField(_("Email"))
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="supporter_rows",
    )
    language = models.CharField(max_length=10, blank=True)
    token = models.CharField(max_length=64, unique=True, default=new_token)
    stripe_customer = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, help_text="Only for us.")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} <{self.email}>"

    @property
    def regular_donation(self):
        """The current one, or else the latest."""
        return self.regular_donations.active().first() or self.regular_donations.first()


class RegularDonationQuerySet(models.QuerySet):
    def active(self):
        """Paid for and not cancelled."""
        return self.filter(confirmed_at__isnull=False, cancelled_at__isnull=True)


class RegularDonation(models.Model):
    """A regular donation, paid online as a Stripe subscription. It starts once the first
    payment is set up, and the welcome email confirms it. It ends any time, by the link in
    their emails or in Stripe's customer portal."""

    INTERVAL_MONTHLY = 1
    INTERVAL_QUARTERLY = 3
    INTERVAL_YEARLY = 12
    INTERVAL_CHOICES = [
        (INTERVAL_MONTHLY, _("monthly")),
        (INTERVAL_QUARTERLY, _("quarterly")),
        (INTERVAL_YEARLY, _("yearly")),
    ]

    supporter = models.ForeignKey(Supporter, on_delete=models.CASCADE, related_name="regular_donations")
    amount = models.DecimalField(
        _("Amount in euros"), max_digits=8, decimal_places=2, validators=[MinValueValidator(MIN_AMOUNT)],
    )
    interval = models.PositiveSmallIntegerField(_("How often"), choices=INTERVAL_CHOICES, default=INTERVAL_MONTHLY)
    stripe_subscription = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # The first payment is set up: the welcome email went out
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    objects = RegularDonationQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.supporter.name}: {self.amount} € / {self.interval}"

    @property
    def is_active(self):
        return bool(self.confirmed_at and not self.cancelled_at)

    def confirm(self):
        self.confirmed_at = timezone.now()
        self.save(update_fields=["confirmed_at"])

    def cancel(self):
        self.cancelled_at = timezone.now()
        self.save(update_fields=["cancelled_at"])


class Donation(models.Model):
    """Money that arrived: recorded from Stripe, or entered by us."""

    supporter = models.ForeignKey(Supporter, on_delete=models.PROTECT, related_name="donations")
    amount = models.DecimalField(max_digits=8, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    received_on = models.DateField(default=timezone.localdate)
    note = models.CharField(max_length=200, blank=True)
    # The Stripe invoice or checkout session it came with: recorded once only
    stripe_id = models.CharField(max_length=255, blank=True, editable=False)

    class Meta:
        ordering = ["-received_on"]
        constraints = [
            models.UniqueConstraint(fields=["stripe_id"], condition=~models.Q(stripe_id=""), name="donation_stripe_once"),
        ]

    def __str__(self):
        return f"{self.amount} € {self.received_on} ({self.supporter.name})"


class StripeEvent(models.Model):
    """The webhook events handled: Stripe may send one more than once."""

    id = models.CharField(max_length=255, primary_key=True)
    received_at = models.DateTimeField(auto_now_add=True)
